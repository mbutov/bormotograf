//! Модели bormo: где лежат, чего не хватает - скачать (#235).
//!
//! `bormotograf model [--timeout С] ЧТО [ИМЯ]` - файлы модели одной строкой JSON:
//!
//! * `asr ИМЯ` - распознавание: encoder, decoder, joiner, tokens;
//! * `voice ИМЯ` - голос Piper: model, tokens, espeak и настройки noise, noise_w, length;
//! * `vad` - детектор речи, `speakers` - отпечатки голоса, `silero` - голоса Silero: model;
//! * `stress` - ударения для Silero: folder или `null`, если их неоткуда взять; `stress cached` -
//!   только уже скачанные;
//! * `list` - каталоги bormo (home) и Hugging Face (hub), что из моделей в нём уже есть.
//!
//! Отказ - `{"failed": "причина", "download": true}` и код 1; download - виновата сеть или диск,
//! а не просьба. Ход загрузки - в stderr.

pub mod catalog;
mod piper;
mod place;
mod store;

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{Value, json};

pub use catalog::HubModel;
pub use place::{home, hub_cache, journals, offline};
pub use store::{Staging, untar};

use catalog::{Catalog, Packed, Voice};
use store::Store;

use crate::fetch::Failure;

/// Настройки синтеза голоса, если в его файле их нет.
const NOISE: f64 = 0.667;
const NOISE_W: f64 = 0.8;
const LENGTH: f64 = 1.0;

/// Разобранная командная строка.
struct Request {
    kind: String,
    name: Option<String>,
    timeout: Duration,
}

impl Request {
    /// Ответ может потребовать загрузки; остальным всё равно, открыт ли stdin.
    fn may_download(&self) -> bool {
        self.kind != "list" && !self.is_cached_only()
    }

    /// `stress cached`: только уже скачанное.
    fn is_cached_only(&self) -> bool {
        self.kind == "stress" && self.name.as_deref() == Some("cached")
    }
}

/// Названия моделей распознавания.
pub fn recognizers() -> Result<Vec<String>, String> {
    Ok(Catalog::load()?.asr.into_keys().collect())
}

/// Файлы модели, недостающие - скачать: ответ команды `model ВИД [ИМЯ]`. Отказ сети оставляет
/// занятый файл: после него процесс должен выйти.
pub fn get(kind: &str, name: Option<&str>) -> Result<Value, Failure> {
    answer(&Request {
        kind: kind.into(),
        name: name.map(str::to_owned),
        timeout: crate::fetch::DEFAULT_TIMEOUT,
    })
}

/// Каталог с библиотекой sherpa-onnx для этой системы; нет его - скачать.
pub fn library() -> Result<PathBuf, Failure> {
    let catalog = Catalog::load().map_err(Failure::Refused)?;
    let system = format!("{}-{}", std::env::consts::OS, std::env::consts::ARCH);
    let package = catalog.library.get(&system).ok_or_else(|| {
        Failure::Refused(format!("для {system} нет готовой библиотеки sherpa-onnx"))
    })?;
    Store::open(crate::fetch::DEFAULT_TIMEOUT)?.libraries(package)
}

/// Каталоги моделей и что из них уже есть: ответ команды `model list`.
pub fn listed() -> Result<Value, String> {
    Catalog::load().map(|catalog| list(&catalog))
}

/// Команда `model`.
pub fn run(args: &[String]) -> Result<(), String> {
    let request = parse(args)?;
    if request.may_download() {
        crate::fetch::exit_with_owner();
    }
    crate::fetch::reply(answer(&request))
}

fn parse(args: &[String]) -> Result<Request, String> {
    let mut request = Request {
        kind: String::new(),
        name: None,
        timeout: crate::fetch::DEFAULT_TIMEOUT,
    };
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        match arg.as_str() {
            "--timeout" => {
                request.timeout = Duration::from_secs(crate::number("--timeout", rest.next())?);
            }
            other if other.starts_with("--") => {
                return Err(format!("непонятный параметр {other:?}"));
            }
            other if request.kind.is_empty() => request.kind = other.into(),
            other => request.name = Some(other.into()),
        }
    }
    match request.kind.as_str() {
        "" => Err("model: что нужно - asr, voice, vad, speakers, stress, silero или list".into()),
        _ => Ok(request),
    }
}

fn answer(request: &Request) -> Result<Value, Failure> {
    let catalog = Catalog::load().map_err(Failure::Refused)?;
    if request.kind == "list" {
        return Ok(list(&catalog));
    }
    let store = Store::open(request.timeout)?;
    let models = Models { catalog, store };
    let name = request.name.as_deref().unwrap_or_default();
    match request.kind.as_str() {
        "asr" => models.recognizer(name),
        "voice" => models.voice(name),
        "vad" => Ok(json!({"model": models.store.file(&models.catalog.vad)?})),
        "silero" => Ok(json!({"model": models.store.file(&models.catalog.silero)?})),
        "speakers" => Ok(json!({"model": models.store.single(&models.catalog.speakers)?})),
        "stress" => Ok(models.stress(request.is_cached_only())),
        other => Err(Failure::Refused(format!("нет вида моделей {other}"))),
    }
}

struct Models {
    catalog: Catalog,
    store: Store,
}

impl Models {
    fn recognizer(&self, name: &str) -> Result<Value, Failure> {
        let folder = self.store.packed(self.asr(name)?)?;
        Ok(json!({
            "encoder": folder.join("encoder.int8.onnx"),
            "decoder": folder.join("decoder.onnx"),
            "joiner": folder.join("joiner.onnx"),
            "tokens": folder.join("tokens.txt"),
        }))
    }

    fn asr(&self, name: &str) -> Result<&Packed, Failure> {
        self.catalog.asr.get(name).ok_or_else(|| {
            let known: Vec<&str> = self.catalog.asr.keys().map(String::as_str).collect();
            let known = known.join(", ");
            Failure::Refused(format!("нет модели распознавания {name}, есть: {known}"))
        })
    }

    fn catalog_voice(&self, name: &str) -> Result<&Voice, Failure> {
        self.catalog.voices.get(name).ok_or_else(|| {
            let known: Vec<&str> = self.catalog.voices.keys().map(String::as_str).collect();
            Failure::Refused(format!("нет голоса {name}, есть: {}", known.join(", ")))
        })
    }

    fn voice(&self, name: &str) -> Result<Value, Failure> {
        let (model, tokens, espeak, config) = match self.catalog_voice(name)? {
            Voice::Sherpa(packed) => {
                let folder = self.store.packed(packed)?;
                let model = format!("ru_RU-{name}-medium.onnx");
                (
                    folder.join(&model),
                    folder.join("tokens.txt"),
                    folder.join("espeak-ng-data"),
                    folder.join(format!("{model}.json")),
                )
            }
            Voice::Piper { hub, github } => {
                let folder = piper::converted(&self.store, name, hub, github)?;
                (
                    folder.join("model.onnx"),
                    folder.join("tokens.txt"),
                    self.espeak()?,
                    folder.join("config.json"),
                )
            }
        };
        let (noise, noise_w, length) = inference(&config);
        Ok(json!({
            "model": model, "tokens": tokens, "espeak": espeak,
            "noise": noise, "noise_w": noise_w, "length": length,
        }))
    }

    /// Словарь произношения. В архиве на GitHub - сам каталог, а не каталог модели, как в общем кэше:
    /// без отдельной проверки Hugging Face спрашивался бы при каждой загрузке голоса (#142).
    fn espeak(&self) -> Result<PathBuf, Failure> {
        const FOLDER: &str = "espeak-ng-data";
        let model = &self.catalog.espeak;
        let archived = self.store.home.join(FOLDER);
        let known = place::complete(&place::snapshot(&model.hub), &model.hub);
        if !known && self.store.hub_is_down() && place::folder_complete(&archived) {
            return Ok(archived);
        }
        match self.store.snapshot_of(&model.hub) {
            Some(path) => Ok(path.join(FOLDER)),
            None => self.store.unpacked(&model.archive),
        }
    }

    fn stress(&self, cached: bool) -> Value {
        let model = &self.catalog.stress;
        let folder = if cached {
            in_hub(model).then(|| place::snapshot(model))
        } else {
            self.store.snapshot_of(model)
        };
        folder.map_or(Value::Null, |folder| json!({"folder": folder}))
    }
}

fn in_hub(model: &HubModel) -> bool {
    place::complete(&place::snapshot(model), model)
}

/// noise, noise_w, length из настроек голоса.
fn inference(config: &Path) -> (f64, f64, f64) {
    let settings: Value = std::fs::read_to_string(config)
        .ok()
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or_default();
    let value = |name: &str, default| settings["inference"][name].as_f64().unwrap_or(default);
    (
        value("noise_scale", NOISE),
        value("noise_w", NOISE_W),
        value("length_scale", LENGTH),
    )
}

fn list(catalog: &Catalog) -> Value {
    let entry = |kind: &str, name: &str, hub: &HubModel| json!({"kind": kind, "name": name, "cached": in_hub(hub)});
    let mut models = Vec::new();
    models.extend(
        catalog
            .asr
            .iter()
            .map(|(name, model)| entry("asr", name, &model.hub)),
    );
    models.extend(
        catalog
            .voices
            .iter()
            .map(|(name, voice)| entry("voice", name, voice.hub())),
    );
    models.push(entry("espeak", "", &catalog.espeak.hub));
    models.push(entry("speakers", "", &catalog.speakers.hub));
    json!({"home": place::home(), "hub": hub_cache(), "models": models})
}
