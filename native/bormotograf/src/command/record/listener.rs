//! Звук - на вход ffmpeg так, чтобы его не получил другой пользователь машины.
//!
//! В Linux и macOS - сокет Unix в каталоге с правами 0700. В ffmpeg для Windows таких сокетов нет: там
//! порт на 127.0.0.1, а подключившийся процесс должен быть этого же пользователя.

use std::io::{ErrorKind, Write};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

#[cfg(unix)]
use unix as system;
#[cfg(windows)]
use windows as system;

#[cfg(windows)]
#[path = "listener/windows.rs"]
mod windows;

const STEP: Duration = Duration::from_millis(20);

/// Ждёт одного подключения ffmpeg.
pub struct Listener(system::Listener);

impl Listener {
    pub fn new() -> Result<Self, String> {
        let listener = system::Listener::new();
        listener
            .map(Self)
            .map_err(|e| format!("звук для ffmpeg: {e}"))
    }

    /// Что дать ffmpeg в -i.
    pub fn url(&self) -> &str {
        &self.0.url
    }

    /// Подключившийся ffmpeg; None - ждать больше не нужно.
    pub fn accept(&self, is_stopped: &AtomicBool) -> Option<Box<dyn Write>> {
        while !is_stopped.load(Ordering::SeqCst) {
            match self.0.accept() {
                Ok(Some(connection)) => return Some(connection),
                Ok(None) => {}
                Err(e) if e.kind() == ErrorKind::WouldBlock => std::thread::sleep(STEP),
                Err(_) => return None,
            }
        }
        None
    }
}

#[cfg(unix)]
mod unix {
    use std::fs::DirBuilder;
    use std::io::Write;
    use std::os::unix::fs::DirBuilderExt;
    use std::os::unix::net::UnixListener;
    use std::path::PathBuf;

    use crate::random_hex;

    pub struct Listener {
        pub url: String,
        listener: UnixListener,
        folder: PathBuf,
    }

    impl Listener {
        pub fn new() -> std::io::Result<Self> {
            let name = random_hex(8).map_err(std::io::Error::other)?;
            let folder = std::env::temp_dir().join(format!("bormo-{name}"));
            DirBuilder::new().mode(0o700).create(&folder)?;
            let address = folder.join("sound");
            let listener = UnixListener::bind(&address)?;
            listener.set_nonblocking(true)?;
            Ok(Self {
                url: format!("unix://{}", address.display()),
                listener,
                folder,
            })
        }

        pub fn accept(&self) -> std::io::Result<Option<Box<dyn Write>>> {
            let (connection, _) = self.listener.accept()?;
            connection.set_nonblocking(false)?; // в macOS наследуется от слушающего
            Ok(Some(Box::new(connection)))
        }
    }

    impl Drop for Listener {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.folder);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read;

    #[cfg(unix)]
    fn connect(url: &str) -> std::os::unix::net::UnixStream {
        std::os::unix::net::UnixStream::connect(url.strip_prefix("unix://").unwrap()).unwrap()
    }

    #[cfg(windows)]
    fn connect(url: &str) -> std::net::TcpStream {
        std::net::TcpStream::connect(url.strip_prefix("tcp://").unwrap()).unwrap()
    }

    #[test]
    fn sound_reaches_who_connected() {
        let listener = Listener::new().unwrap();
        let mut reader = connect(listener.url());
        let mut connection = listener.accept(&AtomicBool::new(false)).unwrap();
        connection.write_all(b"pcm").unwrap();
        drop(connection);
        let mut heard = Vec::new();
        reader.read_to_end(&mut heard).unwrap();
        assert_eq!(heard, b"pcm");
    }

    #[test]
    fn waiting_can_be_stopped() {
        let listener = Listener::new().unwrap();
        assert!(listener.accept(&AtomicBool::new(true)).is_none());
    }

    #[cfg(unix)]
    #[test]
    fn socket_closed_to_others() {
        use std::os::unix::fs::PermissionsExt;
        let listener = Listener::new().unwrap();
        let address = std::path::PathBuf::from(listener.url().strip_prefix("unix://").unwrap());
        let folder = address.parent().unwrap().to_owned();
        let mode = folder.metadata().unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o700);
        drop(listener);
        assert!(!folder.exists());
    }
}
