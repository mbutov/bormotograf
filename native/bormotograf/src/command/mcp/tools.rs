//! Инструменты MCP: имена, описания для агента и параметры (#236).
//!
//! Имена, параметры и их обязательность - часть обещания совместимости (docs/index.md), их сверяет
//! tests/golden/mcp.json. По значениям "default" недостающие параметры дополняет arguments.rs.

use serde_json::{Map, Value, json};

use super::arguments::Arguments;
use super::call::{Call, Refusal};
use super::server::Server;

pub struct Tool {
    pub name: &'static str,
    title: &'static str,
    text: &'static str,
    /// Без этих параметров инструмент не работает.
    pub required: &'static [&'static str],
    /// Имя параметра и его схема.
    pub parameters: Vec<(&'static str, Value)>,
    hints: Value,
    pub run: fn(&Server, &Call, &Arguments) -> Result<String, Refusal>,
}

impl Tool {
    /// Описание, как его ждёт клиент.
    pub fn described(&self) -> Value {
        let parameters = self.parameters.iter();
        let properties: Map<String, Value> = parameters
            .map(|(name, schema)| ((*name).to_owned(), schema.clone()))
            .collect();
        let mut schema = json!({"type": "object", "properties": properties});
        if !self.required.is_empty() {
            schema["required"] = self.required.into();
        }
        json!({"name": self.name, "title": self.title, "description": self.text,
            "inputSchema": schema, "annotations": self.hints})
    }
}

/// Порядок - как в расширении Claude Desktop (mcpb/manifest.json).
pub fn all() -> Vec<Tool> {
    vec![
        say(),
        listen(),
        stop_listening(),
        transcribe(),
        speakers(),
        name(),
        live_start(),
        live_read(),
        live_stop(),
        devices(),
        check(),
        voices(),
        report(),
    ]
}

fn text(description: &str) -> Value {
    json!({"type": "string", "description": description})
}

fn flag(description: &str, default: bool) -> Value {
    json!({"type": "boolean", "description": description, "default": default})
}

/// Инструмент ничего не меняет.
fn reads() -> Value {
    json!({"readOnlyHint": true, "openWorldHint": false})
}

/// Инструмент меняет что-то на этой машине; is_repeatable - повторный вызов ничего не добавит.
fn changes(is_repeatable: Option<bool>) -> Value {
    let mut hints =
        json!({"readOnlyHint": false, "destructiveHint": false, "openWorldHint": false});
    if let Some(is_repeatable) = is_repeatable {
        hints["idempotentHint"] = is_repeatable.into();
    }
    hints
}

fn say() -> Tool {
    Tool {
        name: "say",
        title: "Сказать вслух",
        text: "Озвучить текст по-русски на динамиках пользователя и дождаться конца \
               фразы. Числа, даты, сокращения, английские слова и markdown bormo \
               приводит к произносимому виду сам: писать обычный текст. Ответы звучат \
               по очереди.",
        required: &["text"],
        parameters: vec![
            ("text", text("что сказать")),
            (
                "voice",
                text(
                    "голос: Piper - dmitri (по умолчанию), denis, irina, ruslan (irina и \
                  ruslan - только некоммерческое использование); Silero - xenia, baya, \
                  kseniya, aidar, eugene",
                ),
            ),
            (
                "engine",
                json!({
                    "type": "string",
                    "enum": ["piper", "silero"],
                    "description": "синтез: piper - быстрый, silero - естественнее, первый вызов ставит \
                     torch (несколько минут); по умолчанию - по голосу, без голоса - piper",
                }),
            ),
            (
                "speed",
                json!({
                    "type": "number",
                    "default": 1.0,
                    "description": "только Piper, 1.0 - обычная",
                }),
            ),
            (
                "out",
                text(
                    "записать в файл вместо динамиков: wav, ogg (Opus), mp3, m4a; \
                  абсолютный путь нового файла, существующий не перезаписывается",
                ),
            ),
            (
                "mute_mic",
                flag(
                    "выключить микрофон пользователя, пока звучит фраза: подсказка на \
                  звонке без наушников, чтобы её не услышали собеседники",
                    false,
                ),
            ),
            (
                "seen",
                text(
                    "время последней строки listen, которую ответ учитывает, ЧЧ:ММ:СС; \
                  пользователь сказал ещё - ответ не звучит, а вернутся новые строки",
                ),
            ),
        ],
        run: Server::say,
        hints: changes(Some(false)),
    }
}

fn listen() -> Tool {
    Tool {
        name: "listen",
        title: "Слушать пользователя",
        text: "Дождаться, пока пользователь скажет фразу в микрофон, и вернуть её \
               текстом ([ЧЧ:ММ:СС] текст, по строке на фразу). Фразы, сказанные после \
               прошлого вызова, тоже вернутся. Свой голос (say) агент не услышит.",
        required: &[],
        parameters: vec![
            (
                "timeout",
                json!({
                    "type": "number",
                    "default": 50,
                    "description": "сколько секунд ждать первую фразу (у клиентов предел запроса обычно 60 \
                     с)",
                }),
            ),
            (
                "pause",
                json!({
                    "type": "number",
                    "default": 2.0,
                    "description": "сколько секунд тишины после фразы считать концом реплики",
                }),
            ),
            ("mic", text("микрофон: часть имени или id из devices")),
            (
                "interrupt",
                flag(
                    "пользователь заговорил, пока звучит ответ say, - ответ обрывается; \
                  false - сказанное поверх ответа отбрасывается",
                    true,
                ),
            ),
            (
                "voice",
                text(
                    "только фразы голосом этого человека из справочника голосов (voices): \
                  речь коллег рядом не попадёт",
                ),
            ),
        ],
        run: Server::listen,
        hints: reads(),
    }
}

fn stop_listening() -> Tool {
    Tool {
        name: "stop_listening",
        title: "Закрыть микрофон",
        text: "Перестать слушать микрофон, открытый listen.",
        required: &[],
        parameters: vec![],
        run: Server::stop_listening,
        hints: changes(Some(true)),
    }
}

fn transcribe() -> Tool {
    Tool {
        name: "transcribe",
        title: "Расшифровать файл",
        text: "Распознать аудио- или видеофайл (ogg, m4a, mp3, wav, mp4, mkv и другие): \
               [ЧЧ:ММ:СС] текст от начала файла. speakers=true - разметить по говорящим \
               и сохранить расшифровку рядом с записью (<запись>.txt, если он уже есть \
               - <запись>-2.txt, путь - в ответе); дальше speakers и name. С записью в \
               файл (speakers или out) в ответе путь, число строк и начало текста, \
               целиком - в файле: для длинных записей лучше так.",
        required: &["files"],
        parameters: vec![
            (
                "files",
                json!({
                    "type": "array",
                    "items": {
                        "type": "string",
                    },
                    "minItems": 1,
                    "description": "абсолютные пути к файлам",
                }),
            ),
            (
                "speakers",
                flag(
                    "разметить по говорящим, знакомых подписать по голосу",
                    false,
                ),
            ),
            (
                "num_speakers",
                json!({
                    "type": "integer",
                    "default": 0,
                    "description": "число говорящих, 0 - определить самому; для записи bormo record (своя \
                     дорожка микрофона) - число собеседников без пользователя",
                }),
            ),
            ("timestamps", flag("отметки времени", true)),
            (
                "out",
                text(
                    "новый файл расшифровки .txt или .md (только для одного файла), \
                  существующий не перезаписывается",
                ),
            ),
        ],
        run: Server::transcribe,
        hints: changes(Some(true)),
    }
}

fn speakers() -> Tool {
    Tool {
        name: "speakers",
        title: "Говорящие в расшифровке",
        text: "Говорящие расшифровки transcribe speakers=true: число реплик и примеры, \
               чтобы понять, кто есть кто.",
        required: &["transcript"],
        parameters: vec![
            ("transcript", text("путь к расшифровке")),
            (
                "examples",
                json!({
                    "type": "integer",
                    "default": 5,
                    "description": "примеров на говорящего",
                }),
            ),
        ],
        run: Server::speakers,
        hints: reads(),
    }
}

fn name() -> Tool {
    Tool {
        name: "name",
        title: "Подписать говорящих",
        text: "Подставить имена говорящих в расшифровку и запомнить их голоса: в \
               следующих записях они подпишутся сами.",
        required: &["transcript", "names"],
        parameters: vec![
            ("transcript", text("путь к расшифровке")),
            (
                "names",
                json!({
                    "type": "object",
                    "additionalProperties": {
                        "type": "string",
                    },
                    "description": "метка -> имя, например {\"Говорящий 1\": \"Анна\"}",
                }),
            ),
        ],
        run: Server::name,
        hints: changes(Some(true)),
    }
}

fn live_start() -> Tool {
    Tool {
        name: "live_start",
        title: "Начать расшифровку звонка",
        text: "Начать расшифровку звонка в фоне: микрофон пользователя и звук \
               собеседника (Zoom, Meet, Teams - любой) раздельно. Фразы читать \
               live_read.",
        required: &[],
        parameters: vec![
            (
                "out",
                text("новый файл расшифровки .txt или .md, по умолчанию live-<дата>.txt"),
            ),
            ("mic", text("микрофон: часть имени или id из devices")),
            ("speaker", text("выход, на котором звучит собеседник")),
            ("me", text("подпись пользователя, по умолчанию \"я\"")),
            (
                "them",
                text("подпись собеседника, по умолчанию \"собеседник\""),
            ),
        ],
        run: Server::live_start,
        hints: changes(Some(false)),
    }
}

fn live_read() -> Tool {
    Tool {
        name: "live_read",
        title: "Новые фразы звонка",
        text: "Новые фразы расшифровки звонка с прошлого вызова: [ЧЧ:ММ:СС \
               я|собеседник] текст.",
        required: &[],
        parameters: vec![(
            "wait",
            json!({
                "type": "number",
                "default": 0,
                "description": "сколько секунд ждать, если новых фраз нет",
            }),
        )],
        run: Server::live_read,
        hints: reads(),
    }
}

fn live_stop() -> Tool {
    Tool {
        name: "live_stop",
        title: "Закончить расшифровку звонка",
        text: "Остановить расшифровку звонка, вернуть оставшиеся фразы и путь к файлу.",
        required: &[],
        parameters: vec![],
        run: Server::live_stop,
        hints: changes(Some(true)),
    }
}

fn devices() -> Tool {
    Tool {
        name: "devices",
        title: "Устройства звука",
        text: "Микрофоны и выходы звука: имена и id для mic и speaker. С mic или \
               speaker - запомнить их как устройства bormo по умолчанию (по выбору \
               пользователя), reset - забыть.",
        required: &[],
        parameters: vec![
            (
                "mic",
                text("запомнить микрофон по умолчанию: часть имени или id"),
            ),
            (
                "speaker",
                text("запомнить выход по умолчанию: часть имени или id"),
            ),
            ("reset", flag("забыть запомненные устройства", false)),
        ],
        run: Server::devices,
        hints: changes(None),
    }
}

fn check() -> Tool {
    Tool {
        name: "check",
        title: "Проверка звука",
        text: "Проверка звука вместе с пользователем: какие микрофон и выход возьмёт \
               bormo, фраза через динамики (\"скажите: раз, два, три\"), слышно ли её в \
               микрофоне (эхо, без наушников), ответ пользователя - текст и громкость, \
               советы. Перед вызовом предупредить пользователя: сейчас прозвучит фраза, \
               ответьте на неё. Около 15 с.",
        required: &[],
        parameters: vec![
            ("mic", text("микрофон: часть имени или id")),
            ("speaker", text("выход: часть имени или id")),
        ],
        run: Server::check,
        hints: reads(),
    }
}

fn voices() -> Tool {
    Tool {
        name: "voices",
        title: "Знакомые голоса",
        text: "Имена людей, чьи голоса запомнены для разметки по говорящим.",
        required: &[],
        parameters: vec![],
        run: Server::voices,
        hints: reads(),
    }
}

fn report() -> Tool {
    Tool {
        name: "report",
        title: "Сообщить об ошибке или улучшении",
        text: "Форма новой задачи на GitHub, заполненная агентом: заголовок и поля, \
               которые агент подготовил из разговора. Ошибка bormo - ещё и отчёт в файл \
               (версии, устройства, журнал ошибок; без текста фраз и звука), его \
               пользователь прикладывает к задаче. idea=true - улучшение, отчёт не \
               нужен. Ничего не отправляет: пользователь проверяет форму и сам нажимает \
               \"Create\" (нужен вход в GitHub). open=true - открыть форму в его \
               браузере.",
        required: &[],
        parameters: vec![
            (
                "idea",
                flag("улучшение, а не ошибка: отчёт не нужен", false),
            ),
            ("title", text("заголовок задачи")),
            ("what", text("поле \"Что случилось\"")),
            ("steps", text("поле \"Как повторить\"")),
            (
                "goal",
                text("поле \"Что хотите сделать\" (только idea=true)"),
            ),
            (
                "now",
                text("поле \"Как это делается сейчас и что мешает\" (только idea=true)"),
            ),
            (
                "proposal",
                text("поле \"Как могло бы быть\" (только idea=true)"),
            ),
            ("open", flag("открыть форму в браузере пользователя", false)),
        ],
        run: Server::report,
        hints: changes(None),
    }
}
