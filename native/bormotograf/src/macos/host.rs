//! `host` - запустить команду от имени приложения Бормотограф.app (#110).
//!
//! Разрешения (микрофон, системный звук, запись экрана) macOS выдаёт
//! "ответственному" процессу: обычно это программа, из которой запущена команда
//! (Terminal, приложение агента). Помощник внутри Бормотограф.app перезапускает
//! себя с отказом от ответственности родителя (`responsibility_spawnattrs_setdisclaim`,
//! так делают Terminal, VS Code, Chromium) и сам становится ответственным,
//! а с ним и все его потомки. Затем запускает команду и ждёт её, передавая ей
//! сигналы. Код выхода - её, после сигнала - 128 + номер. Команде - переменная
//! BORMO_NATIVE_APP (путь к приложению): bormo видит, что уже работает от его
//! имени, и не запускает свои процессы через host ещё раз.
//!
//! Приложение переживает обновления bormo и запускает новую bormo помощником, с которым собрано:
//! исправление здесь дойдёт до пользователя, только если сменить номер приложения (app.rs).

use std::ffi::{CStr, CString, OsStr, OsString, c_int};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::ptr;
use std::sync::atomic::{AtomicI32, Ordering};

/// Метка перезапущенного помощника: второй раз не перезапускаться, даже если
/// macOS не сделала его ответственным.
const GUARD: &str = "BORMO_NATIVE_HOSTED";
const APP: &str = "BORMO_NATIVE_APP";
const FORWARDED: [c_int; 4] = [libc::SIGINT, libc::SIGTERM, libc::SIGHUP, libc::SIGQUIT];

type GetResponsible = unsafe extern "C" fn(libc::pid_t) -> libc::pid_t;
type SetDisclaim = unsafe extern "C" fn(*mut libc::posix_spawnattr_t, c_int) -> c_int;

static CHILD: AtomicI32 = AtomicI32::new(0);

/// Функция libSystem по имени: обе - не из публичных заголовков, в старых macOS их может не быть.
fn symbol(name: &CStr) -> Option<*mut libc::c_void> {
    // SAFETY: name - CStr с нулём в конце; dlsym только ищет символ и ничего не вызывает.
    let found = unsafe { libc::dlsym(libc::RTLD_DEFAULT, name.as_ptr()) };
    (!found.is_null()).then_some(found)
}

/// Отвечает ли этот процесс сам за себя (None - macOS не говорит).
fn own_responsible() -> Option<bool> {
    let get = symbol(c"responsibility_get_pid_responsible_for_pid")?;
    // SAFETY: symbol вернул не NULL адрес функции libSystem
    // responsibility_get_pid_responsible_for_pid: pid_t -> pid_t, как GetResponsible.
    let get: GetResponsible = unsafe { std::mem::transmute(get) };
    // SAFETY: getpid без условий.
    let me = unsafe { libc::getpid() };
    // SAFETY: get - функция с сигнатурой GetResponsible (см. выше), аргумент - свой pid.
    Some(unsafe { get(me) } == me)
}

pub fn run(command: &[String]) -> Result<i32, String> {
    if command.is_empty() {
        return Err("host: нужна команда, bormotograf host -- КОМАНДА...".into());
    }
    let hosted = std::env::var_os(GUARD).is_some();
    if own_responsible() == Some(false)
        && !hosted
        && let Some(disclaim) = symbol(c"responsibility_spawnattrs_setdisclaim")
    {
        // SAFETY: symbol вернул не NULL адрес responsibility_spawnattrs_setdisclaim:
        // (posix_spawnattr_t*, int) -> int, как SetDisclaim.
        let disclaim: SetDisclaim = unsafe { std::mem::transmute(disclaim) };
        let me = std::env::current_exe().map_err(|e| format!("host: путь к себе: {e}"))?;
        let mut args = vec![me.into_os_string(), "host".into(), "--".into()];
        args.extend(command.iter().map(OsString::from));
        return spawn_wait(&args, &environment(None), Some(disclaim));
    }
    if own_responsible() == Some(false) {
        eprintln!(
            "# помощник host: macOS не сделала приложение ответственным, разрешения спросят у запустившей программы"
        );
    }
    let args: Vec<OsString> = command.iter().map(OsString::from).collect();
    let me = std::env::current_exe().map_err(|e| format!("host: путь к себе: {e}"))?;
    spawn_wait(&args, &environment(Some(me.as_os_str())), None)
}

/// Окружение для потомка: перезапущенному помощнику - метка перезапуска (app = None),
/// команде - путь к приложению.
fn environment(app: Option<&OsStr>) -> Vec<CString> {
    let mut env: Vec<CString> = std::env::vars_os()
        .filter(|(name, _)| name != GUARD && name != APP)
        .filter_map(|(name, value)| {
            let mut pair = name.into_vec();
            pair.push(b'=');
            pair.extend(value.into_vec());
            CString::new(pair).ok()
        })
        .collect();
    let mark = match app {
        None => format!("{GUARD}=1").into_bytes(),
        Some(path) => [format!("{APP}=").as_bytes(), path.as_bytes()].concat(),
    };
    env.extend(CString::new(mark).ok());
    env
}

extern "C" fn forward(signal: c_int) {
    let child = CHILD.load(Ordering::SeqCst);
    if child > 0 {
        // SAFETY: kill безопасен для сигналов (async-signal-safe), child - pid нашего потомка.
        unsafe { libc::kill(child, signal) };
    }
}

/// Запустить (с отказом от ответственности родителя - disclaim), передавать сигналы, дождаться.
fn spawn_wait(
    args: &[OsString],
    env: &[CString],
    disclaim: Option<SetDisclaim>,
) -> Result<i32, String> {
    let program = args[0].to_string_lossy().into_owned();
    let cstr = |s: &OsStr| CString::new(s.as_bytes()).map_err(|_| format!("host: ноль в {s:?}"));
    let args = args
        .iter()
        .map(|a| cstr(a))
        .collect::<Result<Vec<_>, _>>()?;
    let mut argv: Vec<*mut libc::c_char> = args.iter().map(|a| a.as_ptr().cast_mut()).collect();
    argv.push(ptr::null_mut());
    let mut envp: Vec<*mut libc::c_char> = env.iter().map(|e| e.as_ptr().cast_mut()).collect();
    envp.push(ptr::null_mut());

    for signal in FORWARDED {
        // SAFETY: forward - extern "C" fn(c_int), делает только async-signal-safe kill и атомарное
        // чтение.
        unsafe { libc::signal(signal, forward as *const () as libc::sighandler_t) };
    }
    let mut attr: libc::posix_spawnattr_t = ptr::null_mut();
    let mut pid: libc::pid_t = 0;
    // сигнал между запуском и CHILD.store терялся бы: на это время они задержаны, а потомок
    // получает прежнюю маску (#153)
    let mut blocked: libc::sigset_t = 0;
    let mut previous: libc::sigset_t = 0;
    // SAFETY: все указатели - на живые локальные переменные; argv и envp оканчиваются NULL, их
    // строки (args, env) живут до конца вызова; attr инициализируется и уничтожается здесь же;
    // маска возвращается прежней.
    let code = unsafe {
        libc::sigemptyset(&mut blocked);
        for signal in FORWARDED {
            libc::sigaddset(&mut blocked, signal);
        }
        libc::pthread_sigmask(libc::SIG_BLOCK, &blocked, &mut previous);
        libc::posix_spawnattr_init(&mut attr);
        if let Some(disclaim) = disclaim {
            disclaim(&mut attr, 1);
        }
        let mut flags: libc::c_short = 0;
        libc::posix_spawnattr_getflags(&attr, &mut flags);
        libc::posix_spawnattr_setflags(
            &mut attr,
            flags | libc::POSIX_SPAWN_SETSIGMASK as libc::c_short,
        );
        libc::posix_spawnattr_setsigmask(&mut attr, &previous);
        let code = libc::posix_spawnp(
            &mut pid,
            args[0].as_ptr(),
            ptr::null(),
            &attr,
            argv.as_ptr(),
            envp.as_ptr(),
        );
        libc::posix_spawnattr_destroy(&mut attr);
        if code == 0 {
            CHILD.store(pid, Ordering::SeqCst);
        }
        libc::pthread_sigmask(libc::SIG_SETMASK, &previous, ptr::null_mut());
        code
    };
    if code != 0 {
        return Err(format!(
            "host: {program}: {}",
            std::io::Error::from_raw_os_error(code)
        ));
    }
    let mut status: c_int = 0;
    loop {
        // SAFETY: pid - запущенный нами потомок, status - живая локальная переменная.
        if unsafe { libc::waitpid(pid, &mut status, 0) } == pid {
            break;
        }
        let error = std::io::Error::last_os_error();
        if error.raw_os_error() != Some(libc::EINTR) {
            return Err(format!("host: ожидание {program}: {error}"));
        }
    }
    Ok(if libc::WIFEXITED(status) {
        libc::WEXITSTATUS(status)
    } else {
        128 + libc::WTERMSIG(status)
    })
}
