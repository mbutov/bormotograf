//! Подписки на источники звука и рассылка распознанных фраз.
//!
//! `bormo chat` и `bormo live` не открывают устройства сами, а подписываются на источники:
//! микрофон (`mic`) и звук выхода (`out`), то есть собеседника. Источник открывается при первом
//! подписчике и закрывается после последнего: микрофон не слушается, пока его никто не просил.
//!
//! Эхо собеседника (наушников нет) и голос агента вычитает из микрофона разбор. Что прошло мимо
//! него, отсеивается здесь:
//!
//! * фраза, больше чем наполовину пришедшаяся на ответ агента, если его голос не вычитался для
//!   перебивания (`chat --interrupt`);
//! * после распознавания - фраза микрофона во время ответа почти целиком из слов этого ответа: его
//!   начало, которое подавитель не успел вычесть.

use std::collections::{BTreeMap, HashMap};
use std::path::PathBuf;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::{Map, Value, json};

use super::capture::Capture;
use super::ear::Phrase;
use super::engines::Engines;
use super::playing::Playing;
use super::said::{Said, repeats};
use super::source::{Key, Kind, Recent, Source};
use super::subscriber::Subscriber;
use super::supervisor::Supervisor;
use super::talk::{Talk, is_nod, is_stop};
use super::voices::Voice;
use super::{Limits, RATE, debug, lock, log, random_name};
use crate::answer::marks;
use crate::personal::SAID;
use crate::stream::now;

/// Перебили: звук здесь смолкает не позже (буфер устройства выбрасывается).
const STOP_HERE_S: f64 = 0.2;
/// А на другой машине - не позже чем через столько: ещё и сеть.
const STOP_THERE_S: f64 = 0.5;

/// Не дольше столько ответ ждёт, пока пользователь договорит: шум принимается за речь и не
/// кончается, а длинная речь приходит фразами раньше.
const TURN_S: f64 = 10.0;
const TURN_STEP: Duration = Duration::from_millis(20);
/// Столько проверок подряд никто не говорит - значит, не говорит: между концом речи и её фразой
/// разбор успевает показаться свободным.
const QUIET_STEPS: usize = 3;
/// Перебитый ответ молчит не меньше: в наушниках перебивание замечают раньше, чем начнётся фраза.
const CUT_S: f64 = 0.5;

/// Чем кончилось ожидание, пока пользователь говорит.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Turn {
    /// Он сказал фразу, которой агент ещё не знал.
    Phrase,
    /// Слов не было: кашель, стук, поддакивание.
    Nothing,
    /// Шум не кончается.
    Noise,
}

/// Что просит клиент.
#[derive(Default)]
pub struct Wish {
    pub sources: Vec<Key>,
    /// Модель распознавания; None - по умолчанию.
    pub asr: Option<String>,
    /// Время последней полученной фразы: переподключившемуся клиенту прислать пропущенные.
    pub since: Option<f64>,
    /// Нужен только звук (запись звонка): держать источники открытыми, фраз не слать.
    pub raw: bool,
    /// Присылать, когда речь началась и кончилась.
    pub speech: bool,
    /// Обрывать ответ агента, когда пользователь заговорил.
    pub interrupt: bool,
    /// Только фразы голосом этого человека из справочника.
    pub voice: Option<String>,
}

struct Subscription {
    sources: Vec<Key>,
    client: Arc<Subscriber>,
    asr: Option<String>,
    raw: bool,
    speech: bool,
    interrupt: bool,
    voice: Option<Arc<Voice>>,
}

/// Кому отдать распознанную фразу.
struct Listener {
    client: Arc<Subscriber>,
    asr: Option<String>,
    interrupt: bool,
    voice: Option<Arc<Voice>>,
}

/// Отрезанная фраза в очереди на распознавание.
pub struct Cut {
    pub source: Arc<Source>,
    pub phrase: Phrase,
    pub serial: u64,
}

#[derive(Default)]
struct State {
    last_id: u64,
    subscriptions: BTreeMap<u64, Subscription>,
    sources: HashMap<Key, Arc<Source>>,
}

impl State {
    fn listening<'a>(&'a self, key: &'a Key) -> impl Iterator<Item = &'a Subscription> {
        let all = self.subscriptions.values();
        all.filter(move |subscription| subscription.sources.contains(key))
    }
}

pub struct Hub {
    pub home: PathBuf,
    journals: PathBuf,
    pub limits: Limits,
    pub supervisor: Option<Supervisor>,
    pub said: Said,
    engines: Arc<Engines>,
    playing: Arc<Playing>,
    state: Mutex<State>,
    phrases: Sender<Cut>,
    pub talk: Talk,
}

impl Hub {
    pub fn new(
        folders: (PathBuf, PathBuf),
        limits: Limits,
        supervisor: Option<Supervisor>,
        engines: Arc<Engines>,
        playing: Arc<Playing>,
    ) -> Arc<Self> {
        let (phrases, cut) = channel();
        let (home, journals) = folders;
        let hub = Arc::new(Self {
            home,
            journals,
            limits,
            supervisor,
            said: Said::default(),
            engines,
            playing,
            state: Mutex::default(),
            phrases,
            talk: Talk::default(),
        });
        let own = Arc::clone(&hub);
        std::thread::spawn(move || own.recognize_all(&cut));
        hub
    }

    /// Подхватить захваты, которые сторож держит от прежнего фонового процесса.
    ///
    /// Разбор начинается, когда известны все: накопленному микрофону нужен звук выхода.
    pub fn adopt(self: &Arc<Self>, captures: Vec<(Key, PathBuf)>, supervisor: &Supervisor) {
        let sources: Vec<_> = captures
            .into_iter()
            .map(|(key, path)| {
                let capture = Capture::adopted(&path, supervisor);
                Source::adopt(Arc::clone(self), key, &path, capture)
            })
            .collect();
        let known = sources.iter().map(|one| (one.key.clone(), Arc::clone(one)));
        lock(&self.state).sources.extend(known);
        for source in &sources {
            source.run();
        }
        let hub = Arc::clone(self);
        std::thread::spawn(move || {
            std::thread::sleep(hub.limits.adopt);
            for source in sources {
                hub.close_unwanted(&source);
            }
        });
    }

    /// К подхваченному источнику никто не вернулся - закрыть.
    fn close_unwanted(&self, source: &Arc<Source>) {
        let mut state = lock(&self.state);
        let is_current = state
            .sources
            .get(&source.key)
            .is_some_and(|own| Arc::ptr_eq(own, source));
        if is_current && state.listening(&source.key).next().is_none() {
            state.sources.remove(&source.key);
            drop(state);
            source.close();
        }
    }

    pub fn new_journal(&self, kind: Kind) -> PathBuf {
        self.journals
            .join(format!("{}-{}", kind.name(), random_name()))
    }

    /// Подписать клиента: номер подписки и ответ ему с именами устройств и путями журналов.
    pub fn subscribe(
        self: &Arc<Self>,
        wish: Wish,
        client: &Arc<Subscriber>,
    ) -> Result<(u64, Value), String> {
        let voice = wish
            .voice
            .as_deref()
            .map(|name| Voice::find(&self.home, name));
        let voice = voice.transpose()?.map(Arc::new);
        let id = {
            let mut state = lock(&self.state);
            state.last_id += 1;
            let id = state.last_id;
            let subscription = Subscription {
                sources: Vec::new(),
                client: Arc::clone(client),
                asr: wish.asr.clone(),
                raw: wish.raw,
                speech: wish.speech,
                interrupt: wish.interrupt,
                voice: voice.clone(),
            };
            state.subscriptions.insert(id, subscription);
            id
        };
        let (mut names, mut paths) = (Map::new(), Map::new());
        for key in mic_first(wish.sources.clone()) {
            let listened = self.listen(id, &key, &wish, voice.as_deref(), client);
            let source = listened.inspect_err(|_| self.unsubscribe(id))?;
            let kind = key.kind.name();
            names.insert(kind.into(), source.name().into());
            let path = source.path().to_string_lossy().into_owned();
            paths.insert(kind.into(), path.into());
        }
        Ok((id, json!({"ok": true, "names": names, "paths": paths})))
    }

    /// Добавить подписке id источник key, если надо - открыть его; пропущенное - клиенту.
    fn listen(
        self: &Arc<Self>,
        id: u64,
        key: &Key,
        wish: &Wish,
        voice: Option<&Voice>,
        client: &Subscriber,
    ) -> Result<Arc<Source>, String> {
        let (source, is_new, missed) = self.join(id, key, wish.since);
        self.subscriptions_changed();
        let opened = if is_new {
            source.open()
        } else {
            source.wait_open()
        };
        if let Err(error) = opened {
            if is_new {
                // к источнику мог успеть подписаться другой клиент: он ждал бы фраз вечно
                self.source_failed(&source, &error);
            }
            return Err(error);
        }
        if !wish.raw {
            let missed = missed.iter().filter(|phrase| self.is_by(voice, phrase));
            missed.for_each(|phrase| client.send(phrase.event.clone()));
            if let Some(note) = &*lock(&source.note) {
                client.send(json!({"note": note}));
            }
        }
        Ok(source)
    }

    /// Источник key подписке id: новый ли он и какие фразы клиент пропустил.
    fn join(
        self: &Arc<Self>,
        id: u64,
        key: &Key,
        since: Option<f64>,
    ) -> (Arc<Source>, bool, Vec<Recent>) {
        let mut state = lock(&self.state);
        if let Some(subscription) = state.subscriptions.get_mut(&id) {
            subscription.sources.push(key.clone());
        }
        if let Some(source) = state.sources.get(key) {
            // подписка и память фраз - под одним замком: каждая фраза придёт ровно один раз
            let since = since.unwrap_or(f64::INFINITY);
            let recent = lock(&source.recent);
            let missed = recent.iter().filter(|phrase| phrase.t > since).cloned();
            return (Arc::clone(source), false, missed.collect());
        }
        let source = Source::new(Arc::clone(self), key.clone());
        state.sources.insert(key.clone(), Arc::clone(&source));
        (source, true, Vec::new())
    }

    /// Пропущенная фраза сказана этим голосом. Отпечатка может ещё не быть: фразу распознали, пока
    /// клиента с --voice не было.
    fn is_by(&self, voice: Option<&Voice>, phrase: &Recent) -> bool {
        let Some(voice) = voice else {
            return true;
        };
        let counted = || {
            let sound = phrase.sound.as_deref()?;
            self.engines.print(sound).inspect_err(|e| log(e)).ok()
        };
        let print = phrase
            .print
            .as_deref()
            .map(<[f32]>::to_vec)
            .or_else(counted);
        voice.is_same(print.as_deref())
    }

    pub fn unsubscribe(&self, id: u64) {
        let mut state = lock(&self.state);
        let Some(gone) = state.subscriptions.remove(&id) else {
            return;
        };
        let mut closing = Vec::new();
        for key in gone.sources {
            if state.listening(&key).next().is_none() {
                closing.extend(state.sources.remove(&key));
            }
        }
        drop(state);
        self.subscriptions_changed();
        for source in closing {
            source.close();
        }
    }

    /// Источникам - пересчитать, что им нужно от разбора.
    fn subscriptions_changed(&self) {
        for source in lock(&self.state).sources.values() {
            source.wake();
        }
    }

    /// Закрыть всё; reason - сказать клиентам, почему: им не переподключаться.
    pub fn close(&self, reason: &str) {
        let state = std::mem::take(&mut *lock(&self.state));
        for subscription in state.subscriptions.values() {
            let event = json!({"error": reason, "stopped": true});
            subscription.client.send(event);
        }
        for source in state.sources.values() {
            source.close();
        }
    }

    /// Слушает только запись: фразы никому не нужны.
    pub fn is_only_recorded(&self, key: &Key) -> bool {
        let state = lock(&self.state);
        let mut listening = state.listening(key).peekable();
        listening.peek().is_some() && listening.all(|subscription| subscription.raw)
    }

    /// Кто-то из слушающих микрофон key просит обрывать ответ агента.
    pub fn is_interrupted_by(&self, key: &Key) -> bool {
        let state = lock(&self.state);
        state
            .listening(key)
            .any(|subscription| subscription.interrupt)
    }

    /// Источник выхода той же машины, что у микрофона mic: с любым устройством.
    pub fn out_beside(&self, mic: &Source) -> Option<Arc<Source>> {
        let state = lock(&self.state);
        let mut sources = state.sources.values();
        let beside = |key: &Key| key.kind == Kind::Out && key.host == mic.key.host;
        sources.find(|source| beside(&source.key)).cloned()
    }

    fn mics_of(&self, host: Option<&str>) -> Vec<Arc<Source>> {
        let state = lock(&self.state);
        let of_host = |key: &Key| key.kind == Kind::Mic && key.host.as_deref() == host;
        let mics = state.sources.values().filter(|source| of_host(&source.key));
        mics.cloned().collect()
    }

    /// В источнике key началась или кончилась речь.
    pub fn speech(&self, key: &Key, is_speech: bool) {
        for subscription in lock(&self.state).listening(key) {
            if subscription.speech && !subscription.raw {
                subscription.client.send(json!({"speech": is_speech}));
            }
        }
    }

    /// Пользователь на машине host перебил агента в момент t: ответу - замолчать.
    ///
    /// Образец голоса агента обрежет stopped, когда звук на самом деле смолкнет: иначе хвост ответа
    /// остался бы в микрофоне невычтенным.
    pub fn interrupt(&self, host: Option<&str>, t: f64) {
        self.said.interrupted(host, t);
        self.playing.interrupt(host);
    }

    /// Перед ответом на машине host: дождаться, пока пользователь договорит (#281), а если агент назвал
    /// последнюю прочитанную строку (is_seen) - и пока chat напечатает сказанное (#292).
    ///
    /// Только если агента можно перебить: иначе сказанное поверх ответа и так отбрасывается.
    pub fn wait_turn(&self, host: Option<&str>, is_seen: bool, is_gone: impl Fn() -> bool) -> Turn {
        let began = now();
        let turn = self.wait_quiet(host, began, 0.0, &is_gone);
        let is_over = || is_gone() || now() - began > TURN_S;
        while is_seen && self.talk.is_unprinted(host) && !is_over() {
            std::thread::sleep(TURN_STEP);
        }
        turn
    }

    /// Ответ, начатый на машине host в began, перебит: словами или только звуком (#291).
    pub fn wait_words(&self, host: Option<&str>, began: f64, is_gone: impl Fn() -> bool) -> Turn {
        self.wait_quiet(host, began, CUT_S, is_gone)
    }

    /// Дождаться на машине host тишины, но не меньше least секунд, или фразы, отданной после since.
    fn wait_quiet(
        &self,
        host: Option<&str>,
        since: f64,
        least: f64,
        is_gone: impl Fn() -> bool,
    ) -> Turn {
        let began = now();
        let is_busy = || {
            let mut mics = self.mics_of(host).into_iter();
            mics.any(|mic| mic.is_busy() && self.is_interrupted_by(&mic.key))
        };
        let (mut quiet, mut was_busy) = (0, least > 0.0);
        loop {
            let is_quiet = !is_busy();
            if self.talk.is_heard_since(host, since) {
                return Turn::Phrase;
            }
            was_busy |= !is_quiet;
            quiet = if is_quiet { quiet + 1 } else { 0 };
            let waited = now() - began;
            let is_over = waited >= least && quiet >= if was_busy { QUIET_STEPS } else { 1 };
            if is_over || is_gone() {
                return Turn::Nothing;
            }
            if waited > TURN_S {
                return Turn::Noise;
            }
            std::thread::sleep(TURN_STEP);
        }
    }

    /// Агент начал играть ответ на машине host: образец - её микрофонам.
    pub fn played(&self, host: Option<&str>, start: f64, sound: &Arc<[f32]>, text: &str) {
        self.said.add(host, start, Arc::clone(sound), text);
        for mic in self.mics_of(host) {
            mic.agent_said(start, sound);
        }
    }

    /// Ответ оборван в момент t; звук ещё доигрывает из буфера устройства, по ssh - и сети.
    pub fn stopped(&self, host: Option<&str>, t: f64) {
        let t = t + host.map_or(STOP_HERE_S, |_| STOP_THERE_S);
        self.said.cut(host, t);
        for mic in self.mics_of(host) {
            mic.agent_cut(t);
        }
    }

    /// Источник отказал: подписчикам - ошибка.
    pub fn source_failed(&self, source: &Arc<Source>, error: &str) {
        log(&format!("{}: {error}", source.key.kind.name()));
        let mut state = lock(&self.state);
        for subscription in state.listening(&source.key) {
            if !subscription.raw {
                subscription.client.send(json!({"error": error}));
            }
        }
        let current = state.sources.get(&source.key);
        if current.is_some_and(|own| Arc::ptr_eq(own, source)) {
            state.sources.remove(&source.key);
        }
        drop(state);
        source.fail(error);
    }

    /// Предупреждение об источнике: фразы идут дальше.
    pub fn source_note(&self, source: &Source, note: &str) {
        log(note);
        let state = lock(&self.state);
        *lock(&source.note) = Some(note.into());
        for subscription in state.listening(&source.key) {
            if !subscription.raw {
                subscription.client.send(json!({"note": note}));
            }
        }
    }

    pub fn recognize_later(&self, cut: Cut) {
        let _ = self.phrases.send(cut); // очередь закрыта - процесс выходит
    }

    fn recognize_all(&self, cut: &Receiver<Cut>) {
        for cut in cut {
            // одна фраза не останавливает остальные
            if let Err(e) = self.recognize(&cut) {
                log(&format!("фраза {}: {e}", cut.source.key.kind.name()));
            }
            cut.source.done(cut.serial);
        }
    }

    /// Отсеять голос агента, распознать, запомнить и разослать подписчикам.
    fn recognize(&self, cut: &Cut) -> Result<(), String> {
        let (source, phrase) = (&cut.source, &cut.phrase);
        let (kind, host) = (source.key.kind, source.key.host.as_deref());
        let start = phrase.started;
        let end = start + phrase.sound.len() as f64 / RATE;
        // для перебивания голос агента вычтен, и остаток разбор уже отбросил: по времени ответа
        // выбрасывалась бы и фраза, которой его перебили (#131). Без перебивания - по времени:
        // эхо из динамиков ноутбука подавитель срезает на 2-5 дБ, обрывки проходили речью (#181)
        if !phrase.subtracted && marks::is_echo(&self.home, start, end, host) {
            let kind = kind.name();
            debug(|| format!("{kind}: фраза с {start:.2} пришлась на ответ агента, отброшена"));
            return Ok(());
        }
        if self.is_only_recorded(&source.key) {
            return Ok(());
        }
        if kind == Kind::Mic
            && self.is_interrupted_by(&source.key)
            && self.said.is_opening(host, start, end)
        {
            debug(|| format!("mic: фраза с {start:.2} - начало ответа агента, отброшена"));
            return Ok(());
        }
        let text = self.engines.recognize(&phrase.sound, None)?;
        if kind == Kind::Mic && repeats(&text, &self.said.text(host, start, end)) {
            debug(|| format!("mic: слова агента, отброшена, {SAID}{text}"));
            return Ok(());
        }
        // короткое "стоп" тише эха, которое звучит рядом, и отличить его можно только по словам (#293)
        if phrase.echo && !(is_stop(&text) && self.said.is_during(host, start)) {
            debug(|| format!("mic: остаток эха, отброшен, {SAID}{text}"));
            return Ok(());
        }
        let print = self.print_for(source, &text, &phrase.sound)?;
        let listeners = self.remember(cut, &text, print.as_ref());
        self.deliver(cut, text, print.as_deref(), &listeners)
    }

    /// Отпечаток голоса фразы, если он нужен кому-то из подписчиков.
    fn print_for(
        &self,
        source: &Source,
        text: &str,
        sound: &[f32],
    ) -> Result<Option<Arc<[f32]>>, String> {
        let is_wanted = {
            let state = lock(&self.state);
            state
                .listening(&source.key)
                .any(|subscription| subscription.voice.is_some())
        };
        if text.is_empty() || !is_wanted {
            return Ok(None);
        }
        self.engines.print(sound).map(|print| Some(print.into()))
    }

    /// Запомнить фразу для переподключившихся; кому её отдать.
    ///
    /// Подписчики - после распознавания, оно бывает долгим, и вместе с записью в память:
    /// переподключившийся клиент получит фразу ровно один раз.
    fn remember(&self, cut: &Cut, text: &str, print: Option<&Arc<[f32]>>) -> Vec<Listener> {
        let state = lock(&self.state);
        let key = &cut.source.key;
        if !text.is_empty() {
            let keeps_sound = print.is_none() && key.kind == Kind::Mic;
            cut.source.remember(Recent {
                t: cut.phrase.started,
                event: self.event(cut, text),
                print: print.cloned(),
                sound: keeps_sound.then(|| cut.phrase.sound.as_slice().into()),
            });
        }
        let listeners = state
            .listening(key)
            .filter(|subscription| !subscription.raw);
        let listeners = listeners.map(|subscription| Listener {
            client: Arc::clone(&subscription.client),
            asr: subscription.asr.clone(),
            interrupt: subscription.interrupt,
            voice: subscription.voice.clone(),
        });
        listeners.collect()
    }

    /// Каждому - в его модели распознавания и, с --voice, только его голосом.
    fn deliver(
        &self,
        cut: &Cut,
        text: String,
        print: Option<&[f32]>,
        listeners: &[Listener],
    ) -> Result<(), String> {
        let mut texts = HashMap::from([(None, text)]);
        for listener in listeners {
            if let Some(voice) = listener
                .voice
                .as_ref()
                .filter(|voice| !voice.is_same(print))
            {
                debug(|| format!("фраза - не голос {}, не отдана", voice.name));
                continue;
            }
            if !texts.contains_key(&listener.asr) {
                let asr = listener.asr.as_deref();
                let text = self.engines.recognize(&cut.phrase.sound, asr)?;
                texts.insert(listener.asr.clone(), text);
            }
            let text = &texts[&listener.asr];
            if !text.is_empty() {
                let event = self.event(cut, text);
                if listener.interrupt && cut.source.key.kind == Kind::Mic && event["aside"] != true
                {
                    self.heard(cut, text);
                }
                listener.client.send(event);
            }
        }
        debug(|| {
            let (serial, count) = (cut.serial, listeners.len());
            format!("фраза {serial} отдана {count}, {SAID}{texts:?}")
        });
        Ok(())
    }

    /// Фраза пользователя отдаётся агенту, которого можно перебить.
    fn heard(&self, cut: &Cut, text: &str) {
        let (host, started) = (cut.source.key.host.as_deref(), cut.phrase.started);
        self.talk.heard(host, started);
        // "стоп" короче, чем нужно перебиванию: ответ обрывает сама фраза
        if is_stop(text) && self.said.is_during(host, started) {
            self.interrupt(host, started);
        }
    }

    /// Фраза - подписчикам; aside - поддакивание посреди ответа, а не указание (#291).
    fn event(&self, cut: &Cut, text: &str) -> Value {
        let (key, started) = (&cut.source.key, cut.phrase.started);
        let mut event = json!({"t": started, "who": key.kind.name(), "text": text});
        let is_mic = key.kind == Kind::Mic;
        if is_mic && is_nod(text) && self.said.is_during(key.host.as_deref(), started) {
            event["aside"] = true.into();
        }
        event
    }
}

/// Микрофоны - раньше выхода: в macOS микрофон блютуз-наушников не отдаёт звука, если process tap на
/// их выходе уже открыт; открытый раньше микрофон ему не мешает (#244).
fn mic_first(mut sources: Vec<Key>) -> Vec<Key> {
    sources.sort_by_key(|key| key.kind != Kind::Mic);
    sources
}
