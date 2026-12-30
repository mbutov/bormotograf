//! Экран в сеансе Wayland: портал рабочего стола и PipeWire (Linux).
//!
//! В Wayland программа не может сама снять экран (x11grab там видит пустоту): экран отдаёт портал
//! (xdg-desktop-portal, ScreenCast) после того, как пользователь выбрал экраны в окне системы. Портал
//! отвечает потоками PipeWire, их кадры читает GStreamer (`pipewiresrc`): в ffmpeg захвата PipeWire
//! нет. Кадры идут в ffmpeg через именованный канал в формате y4m, дальше - как у x11grab.
//!
//! Окно выбора появляется в первый раз; портал отдаёт ключ (restore_token), с ним следующая запись
//! берёт те же экраны без вопросов.

use std::collections::HashMap;
use std::os::fd::{AsRawFd, OwnedFd};
use std::path::{Path, PathBuf};
use std::process::{Child, Stdio};
use std::time::{Duration, Instant};

use futures::future::{Either, select};
use futures::{FutureExt, StreamExt};
use serde::{Deserialize, Serialize};
use zbus::as_variant::optional;
use zbus::{Connection, Proxy, Type, Variant, block_on};

use super::is_stop_asked;
use super::screens::Screen;
use crate::disk::Temporary;
use crate::terminal::note;
use crate::{process, programs};

const PORTAL: &str = "org.freedesktop.portal.Desktop";
const PORTAL_PATH: &str = "/org/freedesktop/portal/desktop";
const SCREENCAST: &str = "org.freedesktop.portal.ScreenCast";
const REQUEST: &str = "org.freedesktop.portal.Request";
/// Типы источников: 1 - экраны, 2 - окна.
const MONITOR: u32 = 1;
/// Курсор - в кадре.
const CURSOR_EMBEDDED: u32 = 2;
/// Ключ живёт, пока пользователь не отзовёт разрешение.
const PERSIST_UNTIL_REVOKED: u32 = 2;
const CANCELLED: u32 = 1;

const CALL: Duration = Duration::from_secs(30);
/// Окно выбора экранов ждёт человека.
const ANSWER: Duration = Duration::from_secs(300);
const STEP: Duration = Duration::from_millis(100);
/// Портал GNOME падает, если прошлую запись прервали при открытом окне выбора, и первый запрос к
/// нему отказывает: столько он запускается заново.
const RESTART: Duration = Duration::from_secs(1);
const CLOSE: Duration = Duration::from_secs(5);
const INSPECT: Duration = Duration::from_secs(20);

const GSTREAMER: &str = "gst-launch-1.0";
const GSTREAMER_ADVICE: &str = "нужен GStreamer с PipeWire: пакеты gstreamer1.0-tools и gstreamer1.0-pipewire (Debian, Ubuntu), \
     gstreamer и gst-plugin-pipewire (Arch), gstreamer1-plugins-base-tools и pipewire-gstreamer (Fedora)";

/// Чего не хватает для записи экрана в Wayland; None - всё есть.
pub fn problem() -> Option<String> {
    let is_found = programs::which(GSTREAMER).is_some()
        && programs::which("gst-inspect-1.0").is_some_and(|inspect| {
            programs::run(&programs::line(&inspect, &["pipewiresrc"]), INSPECT).is_ok()
        });
    (!is_found).then(|| GSTREAMER_ADVICE.into())
}

/// Сеанс портала: экраны, выбранные пользователем. Соединение с D-Bus держится всю запись: закрыл -
/// портал закрыл и потоки.
pub struct Portal {
    /// Каждый экран и номер его потока PipeWire.
    streams: Vec<(Screen, u32)>,
    /// Ключ для следующей записи.
    pub token: Option<String>,
    remote: OwnedFd,
    _connection: Connection,
}

/// Ответ портала: поля разных запросов.
#[derive(Default, Deserialize, Serialize, Type)]
#[serde(default)]
#[zbus(signature = "dict")]
struct Answer {
    #[serde(with = "optional", skip_serializing_if = "Option::is_none")]
    session_handle: Option<String>,
    #[serde(with = "optional", skip_serializing_if = "Option::is_none")]
    streams: Option<Vec<(u32, Place)>>,
    #[serde(with = "optional", skip_serializing_if = "Option::is_none")]
    restore_token: Option<String>,
}

/// Размер и место экрана на рабочем столе; старый портал их не говорит.
#[derive(Default, Deserialize, Serialize, Type)]
#[serde(default)]
#[zbus(signature = "dict")]
struct Place {
    #[serde(with = "optional", skip_serializing_if = "Option::is_none")]
    size: Option<(i32, i32)>,
    #[serde(with = "optional", skip_serializing_if = "Option::is_none")]
    position: Option<(i32, i32)>,
}

type Options<'a> = HashMap<&'static str, Variant<'a>>;

impl Portal {
    /// Сеанс, выбор экранов (с ключом token - без окна) и потоки PipeWire.
    pub fn open(token: Option<&str>) -> Result<Self, String> {
        block_on(open(token)).map_err(|reason| format!("экран не получен: {reason}"))
    }

    /// Каналы для ffmpeg, по одному на экран.
    pub fn channels(&self) -> Result<Channels, String> {
        let folder = Temporary::new()?;
        let channel = |(at, (screen, _)): (usize, &(Screen, u32))| {
            let path = folder.join(&format!("screen{at}.y4m"));
            make_channel(&path).map_err(|e| format!("{}: {e}", path.display()))?;
            Ok((screen.clone(), path))
        };
        let screens = self.streams.iter().enumerate().map(channel);
        Ok(Channels {
            screens: screens.collect::<Result<_, String>>()?,
            _folder: folder,
        })
    }

    /// GStreamer на каждый экран: кадры - в каналы.
    pub fn grab(&self, channels: &Channels, fps: u32) -> Result<Grabbers, String> {
        let mut grabbers = Grabbers(Vec::new());
        for ((_, node), (_, channel)) in self.streams.iter().zip(&channels.screens) {
            let started = grabber(&self.remote, *node, fps, channel);
            grabbers.0.push((started?, channel.clone()));
        }
        Ok(grabbers)
    }
}

/// Именованные каналы с кадрами экранов.
pub struct Channels {
    pub screens: Vec<(Screen, PathBuf)>,
    _folder: Temporary,
}

fn make_channel(path: &Path) -> std::io::Result<()> {
    let name = std::ffi::CString::new(path.as_os_str().as_encoded_bytes())?;
    // SAFETY: name - строка с нулём в конце, живёт до конца вызова.
    match unsafe { libc::mkfifo(name.as_ptr(), 0o600) } {
        0 => Ok(()),
        _ => Err(std::io::Error::last_os_error()),
    }
}

/// Запущенные GStreamer; уронить - остановить.
pub struct Grabbers(Vec<(Child, PathBuf)>);

impl Grabbers {
    /// GStreamer упал: сказать об этом и дать ffmpeg, который ещё открывает канал, конец файла - иначе
    /// он ждал бы кадров вечно.
    pub fn is_broken(&mut self) -> bool {
        let broken = self.0.iter_mut().find_map(|(process, channel)| {
            let code = process::code(process.try_wait().ok()??);
            // SIGPIPE - ffmpeg закрыл канал: запись и так заканчивается
            (![0, -libc::SIGPIPE].contains(&code)).then_some((code, channel))
        });
        let Some((code, channel)) = broken else {
            return false;
        };
        note(&format!(
            "\nэкран: GStreamer завершился с кодом {code}, запись останавливается"
        ));
        use std::os::unix::fs::OpenOptionsExt;
        let mut options = std::fs::OpenOptions::new();
        let _ = options
            .write(true)
            .custom_flags(libc::O_NONBLOCK)
            .open(channel);
        true
    }
}

impl Drop for Grabbers {
    fn drop(&mut self) {
        for (process, _) in &self.0 {
            process::terminate(process.id());
        }
        for (process, _) in &mut self.0 {
            if !matches!(process::wait(process, CLOSE), Ok(Some(_))) {
                process::kill_group(process);
                let _ = process.wait();
            }
        }
    }
}

/// Кадры потока node - в канал в формате y4m.
///
/// keepalive-time: при неподвижном экране PipeWire кадров не шлёт, pipewiresrc повторяет последний -
/// видео не замирает и звук не уходит вперёд. Свой сеанс: Ctrl+C терминала получает только bormo,
/// GStreamer он останавливает после ffmpeg.
fn grabber(remote: &OwnedFd, node: u32, fps: u32, channel: &Path) -> Result<Child, String> {
    use std::os::unix::process::CommandExt;

    let fd = remote.as_raw_fd();
    let program = programs::which(GSTREAMER).ok_or(GSTREAMER_ADVICE)?;
    let pause = (1000 / fps).max(1);
    let source =
        format!("pipewiresrc fd={fd} path={node} do-timestamp=true keepalive-time={pause}");
    let format = format!("video/x-raw,format=I420,framerate={fps}/1");
    let chain = format!("{source} ! videoconvert ! videorate ! {format} ! y4menc ! filesink");
    let mut line = programs::line(&program, &["-q"]);
    line.extend(chain.split(' ').map(str::to_owned));
    line.push(format!("location={}", channel.display()));
    let mut command = process::command(&line)?;
    command.stdin(Stdio::null()).stdout(Stdio::null());
    process::detach(&mut command);
    // SAFETY: между fork и exec - только fcntl, она безопасна для сигналов; fd открыт в remote.
    unsafe {
        command.pre_exec(move || match libc::fcntl(fd, libc::F_SETFD, 0) {
            -1 => Err(std::io::Error::last_os_error()),
            _ => Ok(()),
        });
    }
    command.spawn().map_err(|e| format!("{GSTREAMER}: {e}"))
}

async fn open(token: Option<&str>) -> Result<Portal, String> {
    let builder = zbus::connection::Builder::session().method_timeout(CALL);
    let connection = builder.build().await;
    let connection = connection.map_err(|e| format!("нет сеансовой шины D-Bus: {e}"))?;
    let portal = Proxy::new(&connection, PORTAL, PORTAL_PATH, SCREENCAST).await;
    let portal = Calls(portal.map_err(|e| e.to_string())?);
    let session = match portal.session("a").await {
        Err(_) if !is_stop_asked() => {
            std::thread::sleep(RESTART);
            portal.session("b").await?
        }
        session => session?,
    };
    // тип аргумента - путь объекта, хотя в ответе он строкой
    let session = zbus::ObjectPath::try_from(session.as_str()).map_err(|e| e.to_string())?;

    let choice = choice(token, portal.cursor_modes().await);
    let selected = portal.request("SelectSources", choice, CALL, |options| (&session, options));
    selected.await?;
    let started = portal.request("Start", Options::new(), ANSWER, |options| {
        (&session, "", options)
    });
    let answer = started.await?;
    let streams = screens(answer.streams.unwrap_or_default());
    if streams.is_empty() {
        return Err("портал не дал ни одного экрана".into());
    }
    let opening = (&session, Options::new());
    let remote: Result<zbus::OwnedFd, _> = portal.0.call("OpenPipeWireRemote", &opening).await;
    Ok(Portal {
        streams,
        token: answer.restore_token,
        remote: remote
            .map_err(|e| format!("OpenPipeWireRemote: {e}"))?
            .into(),
        _connection: connection.clone(),
    })
}

/// Что показать в окне выбора.
fn choice(token: Option<&str>, cursor_modes: u32) -> Options<'_> {
    let mut choice = Options::from([
        ("types", MONITOR.into()),
        ("multiple", true.into()),
        ("persist_mode", PERSIST_UNTIL_REVOKED.into()),
    ]);
    if cursor_modes & CURSOR_EMBEDDED != 0 {
        choice.insert("cursor_mode", CURSOR_EMBEDDED.into());
    }
    if let Some(token) = token {
        choice.insert("restore_token", token.into());
    }
    choice
}

fn screens(streams: Vec<(u32, Place)>) -> Vec<(Screen, u32)> {
    let is_one = streams.len() == 1;
    let screen = |(at, (node, place)): (usize, (u32, Place))| {
        let (width, height) = place.size.unwrap_or_default();
        let (x, y) = place.position.unwrap_or_default();
        let screen = Screen {
            name: match is_one {
                true => "экран".into(),
                false => format!("экран {}", at + 1),
            },
            width: width.unsigned_abs(),
            height: height.unsigned_abs(),
            x,
            y,
        };
        (screen, node)
    };
    streams.into_iter().enumerate().map(screen).collect()
}

struct Calls<'a>(Proxy<'a>);

impl Calls<'_> {
    /// Открыть сеанс; attempt - буква попытки: имя сеанса не должно повториться.
    async fn session(&self, attempt: &str) -> Result<String, String> {
        let own = format!("bormo{}{attempt}", std::process::id());
        let named = Options::from([("session_handle_token", Variant::from(own.as_str()))]);
        let created = self.request("CreateSession", named, CALL, |options| (options,));
        let handle = created.await?.session_handle;
        handle.ok_or_else(|| "портал не открыл сеанс".into())
    }

    /// Вызов с ответом через сигнал Request.Response: портал отвечает, когда всё готово.
    async fn request<'o, B>(
        &self,
        method: &'static str,
        mut options: Options<'o>,
        limit: Duration,
        body: impl FnOnce(Options<'o>) -> B,
    ) -> Result<Answer, String>
    where
        B: Serialize + zbus::DynamicType,
    {
        let failed = |e: zbus::Error| format!("{method}: {e}");
        let connection = self.0.connection();
        let sender = connection.unique_name().map(ToString::to_string);
        let sender = sender.unwrap_or_default().replace('.', "_");
        let token = format!("bormo{}_{method}", std::process::id());
        let path = format!(
            "{PORTAL_PATH}/request/{}/{token}",
            sender.trim_start_matches(':')
        );
        // подписаться раньше вызова: ответ приходит сразу
        let request = Proxy::new(connection, PORTAL, path, REQUEST).await;
        let request = request.map_err(failed)?;
        let mut responses = request.receive_signal("Response").await.map_err(failed)?;
        options.insert("handle_token", token.into());
        let called = self.0.call_method(method, &body(options)).await;
        called.map_err(failed)?;
        let response = match select(responses.next(), over(limit)).await {
            Either::Left((Some(response), _)) => response,
            Either::Left((None, _)) => return Err("портал пропал".into()),
            Either::Right(_) if is_stop_asked() => return Err("запись остановлена".into()),
            Either::Right(_) => {
                return Err("портал не ответил: окно выбора экранов осталось без ответа".into());
            }
        };
        let body = response.body();
        let (code, answer): (u32, Answer) = body.deserialize().map_err(failed)?;
        match code {
            0 => Ok(answer),
            CANCELLED => Err("выбор экранов отменён".into()),
            code => Err(format!("портал отказал ({method}, код {code})")),
        }
    }

    /// Старый портал не говорит, какой умеет курсор: будет как получится.
    async fn cursor_modes(&self) -> u32 {
        let modes = self.0.get_property("AvailableCursorModes").await;
        modes.unwrap_or(0)
    }
}

/// Срок вышел или запись попросили остановить.
fn over(limit: Duration) -> impl Future<Output = ()> + Unpin {
    let (sender, over) = futures::channel::oneshot::channel::<()>();
    std::thread::spawn(move || {
        let deadline = Instant::now() + limit;
        // ответ уже пришёл - получателя нет
        while Instant::now() < deadline && !is_stop_asked() && !sender.is_canceled() {
            std::thread::sleep(STEP);
        }
    });
    over.map(|_| ())
}

#[cfg(test)]
mod tests {
    use super::*;
    use zbus::wire::serialized::Context;
    use zbus::wire::{LE, to_bytes};

    #[test]
    fn answer_with_unknown_fields() {
        let place = |width: i32| {
            HashMap::from([
                ("size", Variant::from((width, 1080))),
                ("source_type", Variant::from(MONITOR)),
                ("position", Variant::from((-5, 7))),
            ])
        };
        let streams = vec![(41_u32, place(1920)), (42_u32, place(1366))];
        let sent = HashMap::from([
            ("streams", Variant::from(streams)),
            ("persist_mode", Variant::from(2_u32)),
            ("restore_token", Variant::from("ключ")),
        ]);
        let bytes = to_bytes(Context::new(LE, 0), &sent).unwrap();
        let (answer, _): (Answer, _) = bytes.deserialize().unwrap();
        assert_eq!(answer.restore_token.as_deref(), Some("ключ"));
        assert!(answer.session_handle.is_none());
        let found = screens(answer.streams.unwrap());
        let shown: Vec<_> = found
            .iter()
            .map(|(screen, node)| (screen.name.as_str(), screen.size(), screen.x, *node))
            .collect();
        assert_eq!(shown[0], ("экран 1", "1920x1080".into(), -5, 41));
        assert_eq!(shown[1], ("экран 2", "1366x1080".into(), -5, 42));
        assert_eq!(screens(vec![(7, Place::default())])[0].0.name, "экран");
    }

    #[test]
    fn asked_in_the_window() {
        let choice = choice(Some("ключ"), CURSOR_EMBEDDED | 1);
        assert_eq!(choice["cursor_mode"], Variant::from(CURSOR_EMBEDDED));
        assert_eq!(choice["restore_token"], Variant::from("ключ"));
        assert!(!super::choice(None, 1).contains_key("cursor_mode"));
    }

    #[test]
    fn channel_for_owner_only() {
        use std::os::unix::fs::{FileTypeExt, PermissionsExt};
        let folder = Temporary::new().unwrap();
        let path = folder.join("a.y4m");
        make_channel(&path).unwrap();
        let data = path.metadata().unwrap();
        assert!(data.file_type().is_fifo());
        assert_eq!(data.permissions().mode() & 0o777, 0o600);
    }
}
