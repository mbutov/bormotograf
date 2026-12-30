//! Из чего состоит описание команды: слова, ключи, их значения.

/// Команда bormo.
pub struct Command {
    pub name: &'static str,
    /// Строка в списке команд.
    pub summary: &'static str,
    /// Что делает: начало справки команды и раздела man.
    pub description: &'static str,
    /// Команда и пояснение к ней.
    pub examples: &'static [(&'static str, &'static str)],
    /// Раздел документации.
    pub anchor: &'static str,
    pub args: &'static [Arg],
}

/// Сколько значений у ключа или слова.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Count {
    /// Ключ без значения.
    No,
    One,
    Optional,
    Any,
    AtLeastOne,
    Two,
}

/// Каким должно быть значение.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Kind {
    Text,
    Integer,
    Number,
    /// Скорость речи: больше нуля - при нуле была бы тишина, а агент думал бы, что сказано (#145).
    Speed,
}

/// Ключ или слово команды.
#[derive(Clone, Copy, Debug)]
pub struct Arg {
    /// Длинное имя ключа; None - слово без имени.
    pub long: Option<&'static str>,
    pub short: Option<&'static str>,
    /// Имя значения; None - по длинному имени.
    key: Option<&'static str>,
    /// Чем значение названо в справке.
    pub metavar: &'static [&'static str],
    pub count: Count,
    pub kind: Kind,
    pub choices: &'static [&'static str],
    pub default: Option<&'static str>,
    pub help: &'static str,
    /// Ключ можно повторять: значения складываются в список.
    pub is_repeated: bool,
    /// Не показывать в справке.
    pub is_hidden: bool,
    /// Нельзя вместе с другими такими же ключами команды.
    pub is_exclusive: bool,
}

const EMPTY: Arg = Arg {
    long: None,
    short: None,
    key: None,
    metavar: &[],
    count: Count::One,
    kind: Kind::Text,
    choices: &[],
    default: None,
    help: "",
    is_repeated: false,
    is_hidden: false,
    is_exclusive: false,
};

/// Ключ без значения.
pub const fn flag(long: &'static str, help: &'static str) -> Arg {
    Arg {
        long: Some(long),
        count: Count::No,
        help,
        ..EMPTY
    }
}

/// Ключ со значением; названий два - и значений два.
pub const fn option(
    long: &'static str,
    metavar: &'static [&'static str],
    help: &'static str,
) -> Arg {
    Arg {
        long: Some(long),
        metavar,
        count: if metavar.len() == 2 {
            Count::Two
        } else {
            Count::One
        },
        help,
        ..EMPTY
    }
}

/// Слово команды: текст, файл.
pub const fn positional(
    key: &'static str,
    metavar: &'static [&'static str],
    count: Count,
    help: &'static str,
) -> Arg {
    Arg {
        key: Some(key),
        metavar,
        count,
        help,
        ..EMPTY
    }
}

impl Arg {
    pub const fn short(mut self, short: &'static str) -> Self {
        self.short = Some(short);
        self
    }

    pub const fn key(mut self, key: &'static str) -> Self {
        self.key = Some(key);
        self
    }

    pub const fn any(mut self) -> Self {
        self.count = Count::Any;
        self
    }

    pub const fn repeated(mut self) -> Self {
        self.is_repeated = true;
        self
    }

    pub const fn choices(mut self, choices: &'static [&'static str]) -> Self {
        self.choices = choices;
        self
    }

    pub const fn kind(mut self, kind: Kind) -> Self {
        self.kind = kind;
        self
    }

    pub const fn default(mut self, default: &'static str) -> Self {
        self.default = Some(default);
        self
    }

    pub const fn hidden(mut self) -> Self {
        self.is_hidden = true;
        self
    }

    pub const fn exclusive(mut self) -> Self {
        self.is_exclusive = true;
        self
    }

    /// Имя значения: mute_mic у --mute-mic.
    pub fn name(&self) -> String {
        match (self.key, self.long) {
            (Some(key), _) => key.into(),
            (None, long) => long
                .unwrap_or_default()
                .trim_start_matches('-')
                .replace('-', "_"),
        }
    }

    /// Имена ключа: короткое, длинное.
    pub fn names(&self) -> impl Iterator<Item = &'static str> {
        self.short.into_iter().chain(self.long)
    }

    /// Как назвать в сообщении об ошибке: -o/--out, ФАЙЛ.
    pub fn title(&self) -> String {
        match self.long {
            Some(_) => self.names().collect::<Vec<_>>().join("/"),
            None => self.metavar.concat(),
        }
    }

    /// Значение в справке: ФАЙЛ, {a,b}, [АГЕНТ ...]; у ключа без значения - пусто.
    pub fn placeholder(&self) -> String {
        let one = match self.metavar {
            [] => format!("{{{}}}", self.choices.join(",")),
            names => names.join(" "),
        };
        match self.count {
            Count::No => String::new(),
            Count::One | Count::Two => one,
            Count::Optional => format!("[{one}]"),
            Count::Any => format!("[{one} ...]"),
            Count::AtLeastOne => format!("{one} [{one} ...]"),
        }
    }
}
