//! Модели: голоса, распознавание, отпечатки - для фонового процесса и команд, которые считают сами.
//! Каждая - в своём процессе
//! (engine.rs), загружается при первом обращении и держится до выхода.
//!
//! `BORMO_TEST_MODELS` - подмена для тестов: список слов JSON, команда вместо настоящих моделей. К
//! нему добавляются имя модели (`synth`, `recognize`, `voiceprint`, `silero`) и её вариант.

use std::collections::HashMap;
use std::path::Path;
use std::sync::Mutex;
use std::time::Duration;

use serde_json::{Value, json};

use super::engine::{Engine, Reply};
use super::lock;
use crate::own;
use crate::voice::exchange;
use crate::voice::recording::{Answer, Phrase, Trouble};

pub const DEFAULT_ASR: &str = "ru-en";
const DEFAULT_VOICE: &str = "dmitri";
const DEFAULT_SILERO: &str = "xenia";
const SILERO_VOICES: [&str; 5] = ["xenia", "baya", "kseniya", "aidar", "eugene"];
const FAKE: &str = "BORMO_TEST_MODELS";
/// Срок синтеза - на байт текста: обычно буква синтезируется за миллисекунды.
const PER_LETTER: Duration = Duration::from_millis(100);
/// Срок фразы растёт на её длительность: байт float32 16 кГц - 15,6 мкс.
const PER_SOUND_BYTE: Duration = Duration::from_nanos(15_625);

/// Синтезированный ответ.
pub struct Sound {
    pub samples: Vec<f32>,
    pub rate: u32,
}

/// Ход расшифровки файла.
pub enum Step<'a> {
    Stage(&'a str),
    /// Разобрано столько секунд записи из стольких; всего 0 - неизвестно.
    Part {
        done: f64,
        total: f64,
    },
    /// Предупреждение пользователю.
    Note(&'a str),
}

impl<'a> Step<'a> {
    fn of(reply: &'a Reply) -> Self {
        match reply.kind.as_str() {
            "stage" => Self::Stage(&reply.value),
            "note" => Self::Note(&reply.value),
            _ => {
                let mut seconds = reply.value.split(' ').flat_map(str::parse);
                Self::Part {
                    done: seconds.next().unwrap_or(0.0),
                    total: seconds.next().unwrap_or(0.0),
                }
            }
        }
    }
}

pub struct Engines {
    /// Библиотека sherpa-onnx.
    library: String,
    /// Чем запускать Silero: команда без параметров.
    silero: Vec<String>,
    fake: Option<Vec<String>>,
    voices: Mutex<HashMap<(String, String), Engine>>,
    recognizers: Mutex<HashMap<String, Engine>>,
    prints: Mutex<Option<Engine>>,
}

impl Engines {
    pub fn new(library: String, silero: Vec<String>) -> Result<Self, String> {
        let fake = std::env::var(FAKE).ok().filter(|text| !text.is_empty());
        let fake = fake.map(|text| serde_json::from_str(&text));
        Ok(Self {
            library,
            silero,
            fake: fake.transpose().map_err(|e| format!("{FAKE}: {e}"))?,
            voices: Mutex::default(),
            recognizers: Mutex::default(),
            prints: Mutex::default(),
        })
    }

    /// Озвучить text голосом voice движка name (piper, silero).
    pub fn synthesize(
        &self,
        text: &str,
        name: Option<&str>,
        voice: Option<&str>,
        speed: f64,
    ) -> Result<Sound, String> {
        let mut voices = lock(&self.voices);
        let engine = self.voice(&mut voices, name, voice)?;
        let header = format!("say {speed} {}", text.len());
        let reply = engine.ask(&header, text.as_bytes(), |_| ())?;
        Ok(Sound {
            samples: exchange::samples(&reply.data),
            rate: engine.value,
        })
    }

    /// Слова фразы (16 кГц); asr - модель, None - по умолчанию.
    pub fn recognize(&self, sound: &[f32], asr: Option<&str>) -> Result<String, String> {
        let mut recognizers = lock(&self.recognizers);
        let engine = self.recognizer(&mut recognizers, asr)?;
        let reply = engine.ask(&format!("phrase {}", sound.len()), &bytes(sound), |_| ())?;
        Ok(String::from_utf8_lossy(&reply.data).into_owned())
    }

    /// Фразы файла path; said - подсказки агента от начала записи: на дорожке собеседников это не
    /// реплики (#144).
    pub fn transcribe(
        &self,
        path: &Path,
        asr: Option<&str>,
        said: &[(f64, f64)],
        heard: &mut dyn FnMut(Step),
    ) -> Result<Vec<Phrase>, Trouble> {
        let mut request = format!("{}\n", json!({"said": said})).into_bytes();
        request.extend(path.as_os_str().as_encoded_bytes());
        let mut recognizers = lock(&self.recognizers);
        let engine = self.recognizer(&mut recognizers, asr)?;
        let header = format!("file {}", request.len());
        let reply = engine.ask(&header, &request, |step| heard(Step::of(step)))?;
        if reply.kind != "text" {
            return Err(Trouble::Unreadable(reply.value));
        }
        let found: Answer = serde_json::from_slice(&reply.data).map_err(|e| e.to_string())?;
        Ok(found.phrases)
    }

    /// Скачать модель отпечатков голоса заранее, если её ещё нет.
    pub fn fetch_prints(&self) -> Result<(), String> {
        match self.fake {
            Some(_) => Ok(()),
            None => own::ask(&["model", "speakers"]).map(drop),
        }
    }

    /// Отпечаток голоса фразы (16 кГц).
    pub fn print(&self, sound: &[f32]) -> Result<Vec<f32>, String> {
        let mut prints = lock(&self.prints);
        let engine = match &mut *prints {
            Some(engine) => engine,
            empty => {
                let line = self.line("voiceprint", "", || own::ask(&["model", "speakers"]))?;
                empty.insert(Engine::start(line, "отпечаток голоса", PER_SOUND_BYTE)?)
            }
        };
        let reply = engine.ask(&format!("phrase {}", sound.len()), &bytes(sound), |_| ())?;
        Ok(exchange::samples(&reply.data))
    }

    /// Загрузить голос по умолчанию заранее.
    pub fn warm_voice(&self) -> Result<(), String> {
        self.voice(&mut lock(&self.voices), None, None).map(|_| ())
    }

    /// Модель распознавания уже загружена.
    pub fn has_recognizer(&self) -> bool {
        !lock(&self.recognizers).is_empty()
    }

    /// Загрузить модель распознавания заранее, пока пользователь молчит.
    pub fn warm_recognizer(&self, asr: Option<&str>) -> Result<(), String> {
        self.recognizer(&mut lock(&self.recognizers), asr)
            .map(|_| ())
    }

    fn voice<'a>(
        &self,
        voices: &'a mut HashMap<(String, String), Engine>,
        name: Option<&str>,
        voice: Option<&str>,
    ) -> Result<&'a mut Engine, String> {
        let key = match name {
            Some("silero") => {
                let known = voice.filter(|voice| SILERO_VOICES.contains(voice));
                ("silero", known.unwrap_or(DEFAULT_SILERO))
            }
            _ => ("synth", voice.unwrap_or(DEFAULT_VOICE)),
        };
        let (kind, voice) = key;
        let key = (kind.to_owned(), voice.to_owned());
        if !voices.contains_key(&key) {
            let line = match kind {
                "silero" if self.fake.is_none() => self.silero_line(voice)?,
                _ => self.line(kind, voice, || own::ask(&["model", "voice", voice]))?,
            };
            voices.insert(key.clone(), Engine::start(line, "синтез", PER_LETTER)?);
        }
        voices.get_mut(&key).ok_or("нет голоса".into())
    }

    fn recognizer<'a>(
        &self,
        recognizers: &'a mut HashMap<String, Engine>,
        asr: Option<&str>,
    ) -> Result<&'a mut Engine, String> {
        let default = || {
            std::env::var("BORMO_ASR")
                .ok()
                .filter(|name| !name.is_empty())
        };
        let name = asr.map(str::to_owned).or_else(default);
        let name = name.unwrap_or(DEFAULT_ASR.into());
        if !recognizers.contains_key(&name) {
            let files = || {
                let mut files = own::ask(&["model", "asr", &name])?;
                files["vad"] = own::ask(&["model", "vad"])?["model"].take();
                Ok(files)
            };
            let line = self.line("recognize", &name, files)?;
            let engine = Engine::start(line, "распознавание", PER_SOUND_BYTE)?;
            recognizers.insert(name.clone(), engine);
        }
        recognizers.get_mut(&name).ok_or("нет модели".into())
    }

    /// Команда модели kind варианта name; files - её файлы и настройки, недостающее скачивается.
    fn line(
        &self,
        kind: &str,
        name: &str,
        files: impl FnOnce() -> Result<Value, String>,
    ) -> Result<Vec<String>, String> {
        if let Some(fake) = &self.fake {
            let own = [kind, name].map(str::to_owned);
            return Ok(fake.iter().cloned().chain(own).collect());
        }
        let threads = std::env::var("BORMO_THREADS").unwrap_or("4".into());
        let mut line = own::line(&[kind, "--library", &self.library, "--threads", &threads]);
        for (option, value) in files()?.as_object().into_iter().flatten() {
            line.push(format!("--{}", option.replace('_', "-")));
            line.push(own::text_of(value).unwrap_or_else(|| value.to_string()));
        }
        Ok(line)
    }

    /// Команда Silero: torch и модель, если их ещё нет, она ставит сама - это минуты.
    fn silero_line(&self, voice: &str) -> Result<Vec<String>, String> {
        let prepare: Vec<String> = self
            .silero
            .iter()
            .cloned()
            .chain(["--prepare".into()])
            .collect();
        let found = own::ask_line(&prepare)?;
        let model = own::text_of(&found["model"]).ok_or("Silero: нет модели")?;
        let options = ["--model".into(), model, "--voice".into(), voice.to_owned()];
        Ok(self.silero.iter().cloned().chain(options).collect())
    }
}

fn bytes(sound: &[f32]) -> Vec<u8> {
    sound.iter().flat_map(|x| x.to_le_bytes()).collect()
}
