//! Другая машина (`--ssh`): как запускать на ней команды.

use std::time::Duration;

use crate::process;

/// Недоступная машина - отказ за 10 с, а не через минуты по TCP; оборванная связь замечается за
/// 15 с (#211). "--": имя машины, начинающееся с "-", - не параметр ssh (-oProxyCommand=...).
const SSH: [&str; 8] = [
    "ssh",
    "-o",
    "ConnectTimeout=10",
    "-o",
    "ServerAliveInterval=5",
    "-o",
    "ServerAliveCountMax=3",
    "--",
];
/// Проверка и копирование помощника: медленная сеть, но не вечно.
const TIMEOUT: Duration = Duration::from_secs(120);
/// Без XDG_RUNTIME_DIR (сеанс ssh без systemd-logind) сокет PulseAudio и PipeWire не найти.
const RUNTIME_DIR: &str = "XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}";

/// Команда ssh, которая выполнит на машине host строку line.
fn command(host: &str, line: String) -> Vec<String> {
    let mut command: Vec<String> = SSH.iter().map(|&part| part.into()).collect();
    command.extend([host.into(), line]);
    command
}

/// Команда ssh: запустить на машине host помощника helper с параметрами args.
pub fn helper_command(host: &str, helper: &str, args: &str) -> Vec<String> {
    command(host, format!("{RUNTIME_DIR} {} {args}", quoted(helper)))
}

/// Вывод сценария sh на машине host, input - ему на вход.
pub fn script(host: &str, script: &str, input: Vec<u8>) -> Result<String, String> {
    // sh, а не оболочка входа пользователя: в zsh шаблон без совпадений - ошибка всей команды
    let line = command(host, format!("sh -c {}", quoted(script)));
    let done = process::output(&line, input, TIMEOUT).map_err(|e| format!("--ssh {host}: {e}"))?;
    if done.code != 0 {
        let (code, reason) = (done.code, done.reason);
        return Err(format!("--ssh {host}: {reason} (код {code})"));
    }
    Ok(String::from_utf8_lossy(&done.stdout).into_owned())
}

/// Строка одним словом для sh.
pub fn quoted(text: &str) -> String {
    format!("'{}'", text.replace('\'', r#"'"'"'"#))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn host_is_not_an_option() {
        let command = helper_command("-oProxyCommand=x", "/h/it's here", "play");
        assert_eq!(
            command[command.len() - 3..][..2],
            ["--", "-oProxyCommand=x"]
        );
        assert!(
            command
                .last()
                .unwrap()
                .ends_with(r#"'/h/it'"'"'s here' play"#)
        );
    }
}
