//! Команды bormo: описания, примеры, ключи. По ним - разбор, справка и страница bormo(1).

use super::table::{Arg, Command, Count, Kind, flag, option, positional};

/// Модели распознавания: значения --asr и BORMO_ASR.
pub const ASR: &[&str] = &["ru-en", "ru"];

pub const HELP_FLAG: Arg = flag("--help", "показать справку и выйти").short("-h");

/// Ключи самого bormo, без команды.
pub const TOP: &[Arg] = &[
    HELP_FLAG,
    flag("--version", "показать версию и выйти").short("-V"),
];

pub fn find(name: &str) -> Option<&'static Command> {
    all().find(|command| command.name == name)
}

pub fn all() -> impl Iterator<Item = &'static Command> {
    GROUPS.iter().flat_map(|(_, commands)| *commands)
}

const CHAT: Command = Command {
    name: "chat",
    summary: "слушать микрофон и печатать фразы: голосовой ввод",
    description: "Слушает микрофон и печатает каждую фразу строкой \"[ЧЧ:ММ:СС] \
                  текст\", как только вы её договорили: голосовой ввод для агента или \
                  терминала. Заговорили, пока звучит ответ bormo say, - ответ \
                  обрывается, а голос самого агента отбрасывается. Сказали \"пауза\" - \
                  фразы не печатаются, пока не скажете \"продолжаем\". \
                  Остановить - Ctrl+C.",
    examples: &[
        ("bormo chat", "фразы в терминал"),
        ("bormo chat -o фразы.txt", "и в файл"),
        (
            "bormo chat --pause 2",
            "говорите с долгими паузами: ждать конца мысли дольше",
        ),
        (
            "bormo chat --voice \"Иванов Иван\"",
            "только фразы этого человека",
        ),
        (
            "bormo chat --ssh user@ноутбук",
            "микрофон другой Linux-машины",
        ),
    ],
    anchor: "chat",
    args: &[
        option(
            "--asr",
            &[],
            "модель распознавания: ru-en (GigaAM v4, по умолчанию) или ru (GigaAM \
                 v3, только русский)",
        )
        .choices(ASR),
        option("--mic", &["УСТРОЙСТВО"], "микрофон: часть имени или id"),
        option("--ssh", &["ХОСТ"], "микрофон другой машины (Linux)"),
        option("--out", &["ФАЙЛ"], "дописывать фразы ещё и в файл").short("-o"),
        option(
            "--pause",
            &["СЕКУНД"],
            "сколько тишины после фразы - конец мысли: фразы с меньшими паузами печатаются \
                 одной строкой, по умолчанию 1, после оборванной фразы - не меньше 3, 0 - каждая \
                 сразу",
        )
        .kind(Kind::Number)
        .default("1.0"),
        flag(
            "--interrupt",
            "заговорили, пока агент отвечает (say), - ответ обрывается; так и по умолчанию",
        ),
        flag(
            "--no-interrupt",
            "не обрывать ответ: сказанное, пока он звучит, отбрасывается",
        ),
        option(
            "--voice",
            &["ИМЯ"],
            "только фразы голосом этого человека из справочника (bormo voices): \
                 коллеги рядом не мешают",
        ),
        flag("--speech-events", "").hidden(),
        flag(
            "--raw-mic",
            "Windows: микрофон без обработки драйвера - его шумоподавление глушит \
                 начала фраз",
        ),
        flag(
            "--typing",
            "рядом стучат по клавиатуре: стук не продлевает фразу, она печатается раньше",
        ),
        option(
            "--mic-gain",
            &[],
            "тихий микрофон: auto - усиливать в bormo (по умолчанию), system - \
                 подстраивать и громкость входа в системе, off - не усиливать \
                 (BORMO_MIC_GAIN)",
        )
        .choices(&["auto", "system", "off"]),
    ],
};

const SAY: Command = Command {
    name: "say",
    summary: "произнести текст или записать его в звуковой файл",
    description: "Произносит текст голосом Piper или Silero или записывает его в \
                  звуковой файл. Текст - аргументами или из stdin. Числа, даты, \
                  время, валюты и сокращения читаются словами, --dry-run показывает, \
                  как. Ответы нескольких say звучат по очереди.",
    examples: &[
        ("bormo say \"Сборка прошла, тесты зелёные\"", "произнести"),
        (
            "echo текст | bormo say --voice denis",
            "из stdin, другой голос",
        ),
        (
            "bormo say -o ответ.ogg \"текст\"",
            "в файл: wav, ogg, mp3, m4a",
        ),
        (
            "bormo say --dry-run \"в 15:30 до 5 км\"",
            "только показать, как прочтёт",
        ),
        (
            "bormo say --mute-mic \"текст\"",
            "подсказка на звонке без наушников",
        ),
    ],
    anchor: "say",
    args: &[
        positional(
            "text",
            &["ТЕКСТ"],
            Count::Any,
            "что сказать; без него - текст из stdin",
        ),
        option(
            "--engine",
            &[],
            "по умолчанию - по голосу, без голоса - piper",
        )
        .choices(&["piper", "silero"]),
        option(
            "--voice",
            &["ГОЛОС"],
            "Piper: dmitri, denis, irina, ruslan; Silero: xenia, baya, kseniya, \
                 aidar, eugene",
        ),
        option(
            "--speed",
            &["СКОРОСТЬ"],
            "только Piper, 1.0 - обычная, больше - быстрее",
        )
        .kind(Kind::Speed)
        .default("1.0"),
        option("--speaker", &["УСТРОЙСТВО"], "выход: часть имени или id"),
        option("--ssh", &["ХОСТ"], "играть на другой машине (Linux)"),
        option(
            "--out",
            &["ФАЙЛ"],
            "записать в файл вместо воспроизведения: wav, ogg (Opus), mp3, m4a",
        )
        .short("-o"),
        flag("--dry-run", "только напечатать, как текст будет прочитан").short("-n"),
        flag(
            "--mute-mic",
            "выключить микрофон, пока звучит фраза: подсказка на звонке без наушников",
        ),
        option(
            "--mic",
            &["УСТРОЙСТВО"],
            "какой микрофон выключать с --mute-mic, по умолчанию тот, что слушает bormo",
        ),
        option(
            "--seen",
            &["ЧЧ:ММ:СС"],
            "время последней строки bormo chat, учтённой в ответе: сказали ещё - ответ не \
                 звучит, а say печатает новые строки",
        ),
    ],
};

const LIVE: Command = Command {
    name: "live",
    summary: "расшифровка звонка по ходу: вы и собеседник",
    description: "Расшифровывает звонок, пока он идёт: ваш микрофон и звук выхода \
                  (собеседники в Zoom, Meet, Teams) отдельно, строки \"[ЧЧ:ММ:СС \
                  я|собеседник] текст\". Звук не сохраняется. Фразы, пришедшиеся на \
                  ответ bormo say, отбрасываются. Предупреждайте собеседников о \
                  расшифровке. Остановить - Ctrl+C или сигнал TERM.",
    examples: &[
        ("bormo live", "в терминал"),
        ("bormo live -o встреча.txt", "и в файл"),
        ("bormo live --me Иван --them Анна", "свои подписи"),
        (
            "bormo live --ssh user@ноутбук",
            "звонок идёт на другой Linux-машине",
        ),
    ],
    anchor: "live",
    args: &[
        option(
            "--asr",
            &[],
            "модель распознавания: ru-en (GigaAM v4, по умолчанию) или ru (GigaAM \
                 v3, только русский)",
        )
        .choices(ASR),
        option("--mic", &["УСТРОЙСТВО"], "ваш микрофон: часть имени или id"),
        option(
            "--speaker",
            &["УСТРОЙСТВО"],
            "выход, на котором звучит собеседник: часть имени или id",
        ),
        option(
            "--me",
            &["ПОДПИСЬ"],
            "подпись ваших фраз, по умолчанию \"я\"",
        )
        .default("я"),
        option(
            "--them",
            &["ПОДПИСЬ"],
            "подпись фраз собеседников, по умолчанию \"собеседник\"",
        )
        .default("собеседник"),
        option(
            "--ssh",
            &["ХОСТ"],
            "микрофон и звук выхода другой машины (Linux)",
        ),
        option("--out", &["ФАЙЛ"], "дописывать расшифровку ещё и в файл").short("-o"),
        flag(
            "--raw-mic",
            "Windows: микрофон без обработки драйвера - его шумоподавление глушит \
                 начала фраз",
        ),
        flag(
            "--typing",
            "рядом стучат по клавиатуре: стук не продлевает фразу, она печатается раньше",
        ),
        option(
            "--mic-gain",
            &[],
            "тихий микрофон: auto - усиливать в bormo (по умолчанию), system - \
                 подстраивать и громкость входа в системе, off - не усиливать \
                 (BORMO_MIC_GAIN)",
        )
        .choices(&["auto", "system", "off"]),
    ],
};

const RECORD: Command = Command {
    name: "record",
    summary: "записать звонок в файл: звук и экраны",
    description: "Записывает звонок в файл: микрофон, звук собеседников и экраны \
                  отдельными дорожками (mkv, только звук - mka). При первом запуске \
                  спрашивает, что и откуда писать. Текста не даёт: запись \
                  расшифровывает bormo transcribe. Остановить - Ctrl+C или bormo \
                  record --stop.",
    examples: &[
        ("bormo record", "записать"),
        ("bormo record --setup", "заново спросить, что писать"),
        ("bormo record --stop", "остановить из другого окна"),
        (
            "bormo transcribe --speakers call-2026-12-04-153000.mkv",
            "потом - расшифровать",
        ),
    ],
    anchor: "record",
    args: &[
        flag("--setup", "заново спросить, что и откуда писать"),
        flag(
            "--stop",
            "остановить идущую запись (файл закроется правильно)",
        ),
        option(
            "--out",
            &["ФАЙЛ"],
            "файл записи (по умолчанию call-<дата>-<время>.mkv, только звук - \
                 .mka, в каталоге из настроек)",
        )
        .short("-o"),
    ],
};

const TRANSCRIBE: Command = Command {
    name: "transcribe",
    summary: "распознать файлы: звук и видео",
    description: "Распознаёт файлы звука и видео (ogg, opus, m4a, aac, mp3, wav, \
                  flac, mp4, mkv, mka, webm): текст с отметками времени от начала \
                  файла. --speakers размечает по говорящим и подписывает знакомых по \
                  голосу. Запись bormo record делится по дорожкам: вы и собеседники.",
    examples: &[
        ("bormo transcribe запись.m4a", "текст в терминал"),
        ("bormo transcribe -o встреча.txt встреча.mp4", "в файл"),
        (
            "bormo transcribe --plain голосовое.ogg",
            "без отметок времени",
        ),
        (
            "bormo transcribe --speakers созвон.mp4",
            "кто что сказал -> созвон.txt",
        ),
    ],
    anchor: "transcribe",
    args: &[
        option(
            "--asr",
            &[],
            "модель распознавания: ru-en (GigaAM v4, по умолчанию) или ru (GigaAM \
                 v3, только русский)",
        )
        .choices(ASR),
        positional(
            "files",
            &["ФАЙЛ"],
            Count::AtLeastOne,
            "файлы звука или видео",
        ),
        flag("--plain", "без отметок времени"),
        flag("--speakers", "разметить по говорящим, знакомых подписать"),
        option(
            "--num-speakers",
            &["ЧИСЛО"],
            "число говорящих (в записи bormo record - собеседников), по умолчанию \
                 - определить",
        )
        .kind(Kind::Integer)
        .default("0"),
        option(
            "--me",
            &["ПОДПИСЬ"],
            "подпись дорожки микрофона в записи bormo record",
        )
        .default("я"),
        option(
            "--them",
            &["ПОДПИСЬ"],
            "подпись дорожки собеседников без --speakers",
        )
        .default("собеседник"),
        option(
            "--out",
            &["ФАЙЛ"],
            "файл расшифровки (с --speakers по умолчанию <запись>.txt рядом с \
                 записью, если он уже есть - <запись>-2.txt)",
        )
        .short("-o"),
    ],
};

const SPEAKERS: Command = Command {
    name: "speakers",
    summary: "говорящие в расшифровке: число реплик и примеры",
    description: "Показывает говорящих в расшифровке transcribe --speakers: сколько \
                  реплик у каждого и примеры, чтобы понять, кто есть кто, и подписать \
                  их bormo name.",
    examples: &[
        ("bormo speakers созвон.txt", "говорящие и по 5 реплик"),
        ("bormo speakers --examples 10 созвон.txt", "по 10 реплик"),
    ],
    anchor: "speakers",
    args: &[
        positional(
            "transcript",
            &["РАСШИФРОВКА"],
            Count::One,
            "файл расшифровки transcribe --speakers",
        ),
        option(
            "--examples",
            &["ЧИСЛО"],
            "реплик каждого говорящего, по умолчанию 5",
        )
        .kind(Kind::Integer)
        .default("5"),
    ],
};

const NAME: Command = Command {
    name: "name",
    summary: "подставить имена говорящих и запомнить их голоса",
    description: "Подставляет в расшифровку имена вместо \"Говорящий N\" и запоминает \
                  голоса этих людей: в следующих расшифровках с --speakers они \
                  подписываются сами.",
    examples: &[(
        "bormo name созвон.txt \"Говорящий 1=Иванов Иван\" \"Говорящий 2=Петрова Анна\"",
        "",
    )],
    anchor: "speakers",
    args: &[
        positional(
            "transcript",
            &["РАСШИФРОВКА"],
            Count::One,
            "файл расшифровки transcribe --speakers",
        ),
        positional(
            "pairs",
            &["\"Говорящий N=Имя\""],
            Count::AtLeastOne,
            "кого как подписать",
        ),
    ],
};

const VOICES: Command = Command {
    name: "voices",
    summary: "справочник знакомых голосов",
    description: "Справочник людей, которых bormo узнаёт по голосу. Хранятся \
                  отпечатки голоса, а не записи.",
    examples: &[
        ("bormo voices", "кого bormo знает"),
        (
            "bormo voices --add \"Иванов Иван\" я.ogg",
            "запомнить голос по записи",
        ),
        ("bormo voices --forget \"Иванов Иван\"", "забыть человека"),
    ],
    anchor: "speakers",
    args: &[
        option("--forget", &["ИМЯ"], "удалить человека из справочника"),
        option(
            "--add",
            &["ИМЯ", "ФАЙЛ"],
            "запомнить голос по записи, где говорит только этот человек (в записи \
                 bormo record - дорожка микрофона)",
        ),
    ],
};

const CHECK: Command = Command {
    name: "check",
    summary: "проверить звук: фраза через динамики и ваш ответ",
    description: "Проверка звука вместе с вами: секунда тишины (шум микрофона), фраза \
                  через динамики (слышно ли её в микрофоне - эхо без наушников), \
                  затем ваш ответ: распознанный текст и громкость. В конце - советы.",
    examples: &[
        ("bormo check", "проверить звук"),
        ("bormo check --mic гарнитура", "с другим микрофоном"),
    ],
    anchor: "check",
    args: &[
        option("--mic", &["УСТРОЙСТВО"], "микрофон: часть имени или id"),
        option("--speaker", &["УСТРОЙСТВО"], "выход: часть имени или id"),
        option(
            "--seconds",
            &["СЕКУНД"],
            "сколько ждать ответа, по умолчанию 8",
        )
        .kind(Kind::Number)
        .default("8.0"),
    ],
};

const DEVICES: Command = Command {
    name: "devices",
    summary: "устройства звука; запомнить свои по умолчанию",
    description: "Печатает микрофоны и выходы звука и какие из них bormo берёт по \
                  умолчанию. С --mic и --speaker запоминает свои устройства для всех \
                  команд.",
    examples: &[
        ("bormo devices", "устройства и какие по умолчанию"),
        (
            "bormo devices --mic гарнитура --speaker наушники",
            "запомнить свои",
        ),
        ("bormo devices --reset", "забыть: как в системе"),
    ],
    anchor: "check",
    args: &[
        option(
            "--mic",
            &["УСТРОЙСТВО"],
            "запомнить микрофон по умолчанию: часть имени или id",
        )
        .key("set_mic"),
        option(
            "--speaker",
            &["УСТРОЙСТВО"],
            "запомнить выход по умолчанию: часть имени или id",
        )
        .key("set_speaker"),
        flag("--reset", "забыть запомненные устройства: как в системе"),
    ],
};

const SETUP: Command = Command {
    name: "setup",
    summary: "скачать модели заранее",
    description: "Скачивает модели: без ключей - модель распознавания, детектор речи \
                  и голос по умолчанию, остальное - ключами. Уже скачанное не \
                  качается заново. Команды и сами докачивают нужное при первом \
                  запуске, setup - чтобы скачать заранее.",
    examples: &[
        ("bormo setup", "основное"),
        ("bormo setup --speakers", "и разметку по говорящим"),
        ("bormo setup --voice xenia", "голос Silero"),
        ("bormo setup --full", "всё, около 1.1 ГБ"),
    ],
    anchor: "models",
    args: &[
        option(
            "--asr",
            &[],
            "модель распознавания: ru-en (GigaAM v4, по умолчанию) или ru (GigaAM \
                 v3, только русский); можно несколько, all - все",
        )
        .repeated()
        .choices(&["ru-en", "ru", "all"]),
        option(
            "--voice",
            &["ГОЛОС"],
            "голоса (по умолчанию dmitri), можно несколько: Piper - dmitri, \
                 denis, irina, ruslan, all - все они; голос Silero (xenia, baya, \
                 kseniya, aidar, eugene) ставит Silero, как --silero",
        )
        .repeated()
        .choices(&[
            "dmitri", "denis", "irina", "ruslan", "xenia", "baya", "kseniya", "aidar", "eugene",
            "all",
        ]),
        flag(
            "--silero",
            "синтез Silero: torch (около 800 МБ на диске), модель на все его \
                 голоса (139 МБ) и ударения RUAccent (около 220 МБ)",
        ),
        flag("--speakers", "модель разметки по говорящим (27 МБ)"),
        flag(
            "--full",
            "всё: все модели распознавания и голоса Piper, Silero, разметка по говорящим",
        ),
    ],
};

const SERVE: Command = Command {
    name: "serve",
    summary: "фоновый процесс с моделями",
    description: "Фоновый процесс держит модели в памяти и открывает микрофон и выход \
                  за все команды: ответ за доли секунды. Его запускает первая \
                  команда, которой он нужен (say, chat, live), сам он выходит после \
                  30 минут простоя.",
    examples: &[
        ("bormo serve", "запустить заранее"),
        ("bormo serve --idle 120", "и не выходить 2 часа простоя"),
        ("bormo serve --status", "запущен ли и чем занят"),
        ("bormo serve --stop", "остановить"),
    ],
    anchor: "say-server",
    args: &[
        flag("--stop", "остановить фоновый процесс"),
        flag("--status", "запущен ли фоновый процесс"),
        option(
            "--idle",
            &["МИНУТ"],
            "выйти после стольких минут простоя (по умолчанию 30)",
        )
        .kind(Kind::Number),
        flag("--foreground", "в этом терминале, до Ctrl+C: для отладки"),
    ],
};

const STOP: Command = Command {
    name: "stop",
    summary: "остановить всё: запись, фоновый процесс, остальные",
    description: "Останавливает всё: идущую запись (файл закрывается правильно), \
                  фоновый процесс и остальные процессы bormo, кроме MCP-серверов \
                  агентов (bormo mcp).",
    examples: &[("bormo stop", "")],
    anchor: "say-server",
    args: &[],
};

const AGENTS: Command = Command {
    name: "agents",
    summary: "подключение к агентам: скилл, MCP-сервер, обновление",
    description: "Показывает, что подключено к агентам: копии скилла в общих \
                  каталогах скиллов, MCP-сервер в настройках агентов, плагин Claude \
                  Code, расширения Gemini CLI и Claude Desktop. --install-skill \
                  ставит скилл bormo из пакета, без сети. --install-mcp регистрирует \
                  MCP-сервер bormo в агентах: командой самого агента или правкой его \
                  настроек, прежние - в backups/. --update обновляет подключённое до \
                  этой версии, его запускает bormo update.",
    examples: &[
        ("bormo agents", "что подключено"),
        ("bormo agents --install-skill", "поставить скилл"),
        (
            "bormo agents --install-mcp",
            "MCP во все найденные агенты без скилла",
        ),
        (
            "bormo agents --install-mcp claude-desktop cursor",
            "MCP в названные",
        ),
        ("bormo agents --update", "обновить подключённое"),
    ],
    anchor: "agents",
    args: &[
        flag(
            "--install-skill",
            "поставить скилл bormo: в ~/.agents/skills и, если есть Claude Code, \
                 в его каталог скиллов",
        )
        .exclusive(),
        option(
            "--install-mcp",
            &["АГЕНТ"],
            "зарегистрировать MCP-сервер bormo в агентах: названных или во всех \
                 найденных, кроме тех, где уже есть скилл; агенты - claude-code, \
                 codex, gemini, opencode, vscode, claude-desktop, cursor",
        )
        .any()
        .choices(&[
            "claude-code",
            "codex",
            "gemini",
            "opencode",
            "vscode",
            "claude-desktop",
            "cursor",
        ])
        .exclusive(),
        flag(
            "--update",
            "обновить подключённое до этой версии bormo (его запускает bormo update)",
        )
        .exclusive(),
    ],
};

const MCP: Command = Command {
    name: "mcp",
    summary: "MCP-сервер для агентов (stdio)",
    description: "MCP-сервер для агентов по stdio: инструменты say, listen, \
                  transcribe, live и др. Его запускает агент по своим настройкам, \
                  вручную он не нужен.",
    examples: &[(
        "claude mcp add bormo -- bormo mcp",
        "подключить к Claude Code",
    )],
    anchor: "agents-mcp",
    args: &[],
};

const UPDATE: Command = Command {
    name: "update",
    summary: "обновить bormo и подключения к агентам",
    description: "Ставит последнюю или указанную версию bormo с PyPI и обновляет \
                  подключения к агентам: скилл, плагин Claude Code, расширения. Раз в \
                  день bormo сам проверяет, нет ли новой версии, и пишет об этом \
                  строкой.",
    examples: &[
        ("bormo update", "последняя версия"),
        ("bormo update 0.12.0", "определённая"),
        (
            "bormo update --check-period 1w",
            "проверять новую версию раз в неделю",
        ),
    ],
    anchor: "versions",
    args: &[
        positional(
            "target",
            &["ВЕРСИЯ"],
            Count::Optional,
            "определённая версия, по умолчанию последняя",
        ),
        flag(
            "--no-agents",
            "не обновлять подключения к агентам (скилл, плагин Claude Code, расширения)",
        ),
        option(
            "--check-period",
            &["СРОК"],
            "как часто проверять новую версию: 12h, 3d, 2w, 1m (месяц), 0 - не \
                 проверять; запоминается в ~/.config/bormotograf/config.json, по \
                 умолчанию 1d",
        ),
    ],
};

const REPORT: Command = Command {
    name: "report",
    summary: "отчёт для задачи об ошибке или форма улучшения",
    description: "Собирает отчёт для задачи об ошибке: версии, устройства, модели, \
                  последние ошибки и конец журнала, без текста фраз, звука и \
                  отпечатков голосов. Сам ничего не отправляет: печатает путь к файлу \
                  и ссылку на форму задачи на GitHub. Заголовок и поля формы можно \
                  заполнить ключами: так делает агент, пользователю остаётся \
                  проверить и отправить.",
    examples: &[
        ("bormo report", "отчёт и ссылка на форму"),
        ("bormo report --open", "и открыть форму в браузере"),
        ("bormo report --idea", "форма улучшения"),
        (
            "bormo report --open --title=\"live молчит\" --what=\"...\"",
            "форма, заполненная агентом",
        ),
    ],
    anchor: "feedback",
    args: &[
        option(
            "--out",
            &["ФАЙЛ"],
            "файл отчёта (по умолчанию reports/report-<время>.md в каталоге bormotograf)",
        )
        .short("-o"),
        flag("--open", "открыть форму задачи на GitHub в браузере"),
        flag("--idea", "улучшение: только форма задачи, без отчёта"),
        option("--title", &["ТЕКСТ"], "заголовок задачи").default(""),
        option("--what", &["ТЕКСТ"], "поле формы \"Что случилось\"").default(""),
        option("--steps", &["ТЕКСТ"], "поле формы \"Как повторить\"").default(""),
        option("--goal", &["ТЕКСТ"], "поле формы \"Что хотите сделать\"").default(""),
        option(
            "--now",
            &["ТЕКСТ"],
            "поле формы \"Как это делается сейчас и что мешает\"",
        )
        .default(""),
        option("--proposal", &["ТЕКСТ"], "поле формы \"Как могло бы быть\"").default(""),
    ],
};

const HELP: Command = Command {
    name: "help",
    summary: "справка по bormo или по команде",
    description: "Справка по bormo или по одной команде: то же, что bormo --help и \
                  bormo КОМАНДА --help.",
    examples: &[
        ("bormo help", "все команды"),
        ("bormo help live", "одна команда"),
    ],
    anchor: "help",
    args: &[positional(
        "topic",
        &["КОМАНДА"],
        Count::Optional,
        "команда; без неё - все команды",
    )],
};

const MAN: Command = Command {
    name: "man",
    summary: "страница руководства bormo(1)",
    description: "Страница руководства bormo(1): все команды, ключи, переменные \
                  окружения и файлы. В Linux и macOS bormo сам кладёт её рядом со \
                  своим каталогом программ и обновляет вместе с собой, так что \
                  работает и man bormo. В Windows - текстом.",
    examples: &[
        ("bormo man", "показать"),
        ("bormo man --roff > bormo.1", "исходник страницы"),
    ],
    anchor: "help",
    args: &[flag("--roff", "напечатать исходник страницы (roff)")],
};

pub const GROUPS: &[(&str, &[Command])] = &[
    ("Голосовой разговор и озвучка", &[CHAT, SAY]),
    ("Звонки и встречи", &[LIVE, RECORD, TRANSCRIBE]),
    ("Кто что сказал", &[SPEAKERS, NAME, VOICES]),
    ("Звук и модели", &[CHECK, DEVICES, SETUP]),
    ("Фоновый процесс", &[SERVE, STOP]),
    ("Агенты", &[AGENTS, MCP]),
    ("Сама утилита", &[UPDATE, REPORT, HELP, MAN]),
];

pub const ENVIRONMENT: &[(&str, &str)] = &[
    (
        "BORMO_MIC, BORMO_SPEAKER",
        "микрофон и выход по умолчанию: часть имени или id из bormo devices; ключи \
         --mic и --speaker важнее",
    ),
    (
        "BORMO_ASR",
        "модель распознавания: ru-en (GigaAM v4, по умолчанию) или ru (GigaAM v3)",
    ),
    (
        "BORMO_MIC_GAIN",
        "усиление тихого микрофона: auto, system, off - как --mic-gain",
    ),
    (
        "BORMO_MODELS",
        "каталог bormo: модели не с Hugging Face, голоса, журналы",
    ),
    (
        "BORMO_THREADS",
        "потоки процессора для распознавания, по умолчанию 4",
    ),
    (
        "BORMO_SERVE_IDLE",
        "через сколько минут простоя выходит фоновый процесс, по умолчанию 30",
    ),
    (
        "BORMO_NO_SERVER=1",
        "без фонового процесса: каждая команда сама загружает модели",
    ),
    ("BORMO_NO_UPDATE_CHECK=1", "не проверять новую версию"),
    (
        "HF_ENDPOINT",
        "зеркало Hugging Face, например https://hf-mirror.com",
    ),
];

pub const FILES: &[(&str, &str)] = &[
    (
        "~/.config/bormotograf/config.json",
        "настройки: устройства по умолчанию, запись, проверка версии",
    ),
    (
        "~/.cache/bormotograf/",
        "каталог bormo (BORMO_MODELS), в Windows %LOCALAPPDATA%\\bormotograf: модели, \
         справочник голосов voices/, журналы server.log и errors.log, отчёты reports/",
    ),
    ("~/.cache/huggingface/hub/", "модели с Hugging Face"),
];

#[cfg(test)]
mod tests {
    use super::*;
    use crate::command::agents::mcp;
    use crate::models::catalog::Catalog;

    fn choices(command: &str, long: &str) -> Vec<&'static str> {
        let args = find(command).unwrap().args;
        let arg = args.iter().find(|arg| arg.long == Some(long)).unwrap();
        arg.choices.to_vec()
    }

    fn sorted(mut names: Vec<&str>) -> Vec<&str> {
        names.sort_unstable();
        names
    }

    #[test]
    fn agents_are_known() {
        assert_eq!(choices("agents", "--install-mcp"), mcp::known());
    }

    #[test]
    fn models_are_in_catalog() {
        let catalog = Catalog::load().unwrap();
        let known: Vec<&str> = catalog.asr.keys().map(String::as_str).collect();
        assert_eq!(sorted(ASR.to_vec()), sorted(known));
        let voices = choices("setup", "--voice");
        for voice in catalog.voices.keys() {
            assert!(voices.contains(&voice.as_str()), "{voice}");
        }
        for voice in crate::silero::VOICES {
            assert!(voices.contains(&voice), "{voice}");
        }
    }

    #[test]
    fn names_are_unique() {
        for command in all() {
            assert_eq!(find(command.name).unwrap().summary, command.summary);
            let names = sorted(command.args.iter().flat_map(Arg::names).collect());
            let mut unique = names.clone();
            unique.dedup();
            assert_eq!(names, unique, "{}", command.name);
        }
    }
}
