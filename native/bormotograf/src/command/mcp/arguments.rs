//! Аргументы инструмента: проверка по его схеме до запуска чего-либо.

use serde_json::{Map, Number, Value};

use super::tools::Tool;

/// Проверенные аргументы: недостающие - со значением по умолчанию из схемы.
pub struct Arguments(Map<String, Value>);

impl Arguments {
    pub fn check(tool: &Tool, mut given: Map<String, Value>) -> Result<Self, String> {
        for name in tool.required {
            if given.get(*name).is_none_or(is_empty) {
                return Err(format!("не задан {name}"));
            }
        }
        // клиенты шлют необязательные параметры явным null: как не заданные
        given.retain(|name, value| !value.is_null() || !tool.has(name));
        for (name, value) in &mut given {
            let schema = tool.schema(name).ok_or_else(|| unknown(tool, name))?;
            conform(name, value, schema)?;
        }
        for (name, schema) in &tool.parameters {
            if let Some(default) = schema.get("default") {
                given.entry(*name).or_insert_with(|| default.clone());
            }
        }
        Ok(Self(given))
    }

    /// Непустой текст.
    pub fn text(&self, name: &str) -> Option<&str> {
        self.0.get(name)?.as_str().filter(|text| !text.is_empty())
    }

    pub fn number(&self, name: &str) -> f64 {
        self.0.get(name).and_then(Value::as_f64).unwrap_or_default()
    }

    pub fn is_set(&self, name: &str) -> bool {
        self.0.get(name) == Some(&Value::Bool(true))
    }

    pub fn texts(&self, name: &str) -> Vec<&str> {
        let list = self.0.get(name).and_then(Value::as_array);
        list.into_iter().flatten().flat_map(Value::as_str).collect()
    }

    /// Поля объекта: имя и текст.
    pub fn pairs(&self, name: &str) -> Vec<(&str, &str)> {
        let fields = self.0.get(name).and_then(Value::as_object);
        let pairs = fields.into_iter().flatten();
        pairs
            .filter_map(|(name, value)| Some((name.as_str(), value.as_str()?)))
            .collect()
    }

    /// Заданные текстовые параметры ключами команды bormo с теми же именами. Одним словом
    /// `--имя=текст`: текст, начатый с "-", не примут за ключ (#227).
    pub fn options(&self, names: &[&str]) -> Vec<String> {
        let given = names
            .iter()
            .filter_map(|name| Some(format!("--{name}={}", self.text(name)?)));
        given.collect()
    }
}

impl Tool {
    fn schema(&self, parameter: &str) -> Option<&Value> {
        let mut parameters = self.parameters.iter();
        parameters
            .find(|(name, _)| *name == parameter)
            .map(|(_, schema)| schema)
    }

    fn has(&self, parameter: &str) -> bool {
        self.schema(parameter).is_some()
    }
}

fn unknown(tool: &Tool, name: &str) -> String {
    let known: Vec<&str> = tool.parameters.iter().map(|(name, _)| *name).collect();
    let known = match known.is_empty() {
        true => "никаких".to_owned(),
        false => known.join(", "),
    };
    format!("нет параметра {name}, есть: {known}")
}

fn is_empty(value: &Value) -> bool {
    match value {
        Value::Null => true,
        Value::String(text) => text.is_empty(),
        Value::Array(list) => list.is_empty(),
        Value::Object(fields) => fields.is_empty(),
        _ => false,
    }
}

/// Тип и допустимые значения; 2.0 для целого - тоже целое.
fn conform(name: &str, value: &mut Value, schema: &Value) -> Result<(), String> {
    let kind = schema["type"].as_str().unwrap_or_default();
    let is_right = match kind {
        "string" => value.is_string(),
        "boolean" => value.is_boolean(),
        "number" => value.is_number(),
        "integer" => match whole(value) {
            Some(number) => {
                *value = Value::Number(number);
                true
            }
            None => false,
        },
        "array" => value
            .as_array()
            .is_some_and(|list| list.iter().all(Value::is_string)),
        "object" => value
            .as_object()
            .is_some_and(|fields| fields.values().all(Value::is_string)),
        _ => false,
    };
    if !is_right {
        return Err(format!("{name}: нужен {}", described(kind)));
    }
    let allowed = schema.get("enum").and_then(Value::as_array);
    match allowed.filter(|allowed| !allowed.contains(value)) {
        Some(allowed) => {
            let allowed: Vec<&str> = allowed.iter().flat_map(Value::as_str).collect();
            Err(format!("{name}: одно из {}", allowed.join(", ")))
        }
        None => Ok(()),
    }
}

/// Внутри массива и объекта у всех инструментов - строки.
fn described(kind: &str) -> String {
    match kind {
        "array" | "object" => format!("{kind} со значениями string"),
        _ => kind.to_owned(),
    }
}

fn whole(value: &Value) -> Option<Number> {
    if value.is_i64() {
        return value.as_i64().map(Number::from);
    }
    let number = value.as_f64()?;
    // целые до 2^53 f64 хранит точно
    let is_whole = number.fract() == 0.0 && number.abs() < 2_f64.powi(53);
    is_whole.then(|| Number::from(number as i64))
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::super::tools;
    use super::*;

    fn check(name: &str, given: Value) -> Result<Arguments, String> {
        let tool = tools::all().into_iter().find(|tool| tool.name == name);
        Arguments::check(&tool.unwrap(), given.as_object().unwrap().clone())
    }

    #[test]
    fn wrong_arguments_refused() {
        for (tool, given, reason) in [
            ("say", json!({}), "не задан text"),
            ("say", json!({"text": ""}), "не задан text"),
            (
                "say",
                json!({"text": "да", "speed": "быстро"}),
                "speed: нужен number",
            ),
            (
                "say",
                json!({"text": "да", "speed": true}),
                "speed: нужен number",
            ),
            (
                "say",
                json!({"text": "да", "engine": "espeak"}),
                "engine: одно из piper, silero",
            ),
            (
                "voices",
                json!({"all": true}),
                "нет параметра all, есть: никаких",
            ),
            (
                "listen",
                json!({"x": null}),
                "нет параметра x, есть: timeout, pause, mic, interrupt, voice",
            ),
            (
                "transcribe",
                json!({"files": ["a"], "num_speakers": 2.5}),
                "num_speakers: нужен integer",
            ),
            (
                "transcribe",
                json!({"files": [1]}),
                "files: нужен array со значениями string",
            ),
        ] {
            assert_eq!(check(tool, given).err().as_deref(), Some(reason));
        }
    }

    #[test]
    fn defaults_filled() {
        let given = json!({"files": ["a.wav"], "num_speakers": 2.0, "out": null});
        let given = check("transcribe", given).unwrap();
        assert_eq!(given.texts("files"), ["a.wav"]);
        assert_eq!(given.0["num_speakers"], json!(2));
        assert!(given.is_set("timestamps") && !given.is_set("speakers"));
        assert_eq!(given.text("out"), None);
        let given = check("live_start", json!({"mic": "м", "me": "-я"})).unwrap();
        assert_eq!(
            given.options(&["mic", "speaker", "me"]),
            ["--mic=м", "--me=-я"]
        );
    }
}
