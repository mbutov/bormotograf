//! Параметры команд голоса: файлы и числа, все - с именем и значением.

use std::str::FromStr;

pub struct Options {
    command: &'static str,
    args: Vec<String>,
}

impl Options {
    pub fn new(command: &'static str, args: &[String]) -> Self {
        Self {
            command,
            args: args.to_vec(),
        }
    }

    /// Обязательный параметр - файл или каталог, который есть.
    pub fn path(&mut self, name: &str) -> Result<String, String> {
        let value = self
            .take(name)?
            .ok_or_else(|| format!("{}: нужно {name}", self.command))?;
        match std::path::Path::new(&value).exists() {
            true => Ok(value),
            false => Err(format!("{name}: нет файла {value}")),
        }
    }

    pub fn number<T: FromStr>(&mut self, name: &str, default: T) -> Result<T, String> {
        match self.take(name)? {
            None => Ok(default),
            Some(value) => value
                .parse()
                .map_err(|_| format!("{name}: нужно число, а не {value:?}")),
        }
    }

    /// Все параметры разобраны.
    pub fn nothing_else(&self) -> Result<(), String> {
        match self.args.first() {
            None => Ok(()),
            Some(other) => Err(format!("{}: непонятный параметр {other:?}", self.command)),
        }
    }

    fn take(&mut self, name: &str) -> Result<Option<String>, String> {
        // имена - на чётных местах: значение может совпасть с именем
        let Some(i) = self.args.iter().step_by(2).position(|arg| arg == name) else {
            return Ok(None);
        };
        if i * 2 + 1 >= self.args.len() {
            return Err(format!("{name}: нужно значение"));
        }
        self.args.remove(i * 2);
        Ok(Some(self.args.remove(i * 2)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn options(list: &[&str]) -> Options {
        let args: Vec<String> = list.iter().map(|x| x.to_string()).collect();
        Options::new("synth", &args)
    }

    #[test]
    fn values_by_name() {
        let mut found = options(&["--threads", "3", "--model", ".", "--noise", "0.5"]);
        assert_eq!(found.path("--model"), Ok(".".into()));
        assert_eq!(found.number("--noise", 1.0), Ok(0.5));
        assert_eq!(found.number("--length", 1.0), Ok(1.0));
        assert!(found.nothing_else().is_err());
        assert_eq!(found.number("--threads", 1), Ok(3));
        assert_eq!(found.nothing_else(), Ok(()));
    }

    #[test]
    fn errors_name_what_is_wrong() {
        let path = |list: &[&str]| options(list).path("--library").unwrap_err();
        assert_eq!(path(&[]), "synth: нужно --library");
        assert_eq!(path(&["--library"]), "--library: нужно значение");
        assert_eq!(
            path(&["--library", "нет-такого.so"]),
            "--library: нет файла нет-такого.so"
        );
        assert_eq!(
            options(&["--noise", "много"]).number("--noise", 1.0),
            Err("--noise: нужно число, а не \"много\"".into())
        );
        assert_eq!(
            options(&["--loud", "1"]).nothing_else(),
            Err("synth: непонятный параметр \"--loud\"".into())
        );
    }
}
