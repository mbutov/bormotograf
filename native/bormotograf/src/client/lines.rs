//! Строки, которые процесс присылает по соединению.

use std::io::{ErrorKind, Read};
use std::net::TcpStream;
use std::time::{Duration, Instant};

use super::call::Trouble;

/// Пока строки нет, клиент так часто делает остальное: показывает загрузку моделей.
const STEP: Duration = Duration::from_millis(500);

pub struct Lines {
    connection: TcpStream,
    /// Пришедшее, но ещё не отданное.
    data: Vec<u8>,
}

impl Lines {
    pub fn new(connection: TcpStream) -> Self {
        let data = Vec::new();
        Self { connection, data }
    }

    /// Следующая строка не позже limit; waiting - что делать, пока её нет.
    pub fn next(
        &mut self,
        limit: Option<Duration>,
        mut waiting: impl FnMut(),
    ) -> Result<Vec<u8>, Trouble> {
        let started = Instant::now();
        let step = limit.map_or(STEP, |limit| limit.min(STEP));
        let set = self.connection.set_read_timeout(Some(step));
        set.map_err(|_| Trouble::Lost)?;
        let mut chunk = [0; 1 << 12];
        let mut seen = 0;
        loop {
            if let Some(end) = self.data[seen..].iter().position(|byte| *byte == b'\n') {
                let rest = self.data.split_off(seen + end + 1);
                return Ok(std::mem::replace(&mut self.data, rest));
            }
            seen = self.data.len();
            match self.connection.read(&mut chunk) {
                Ok(0) => return Err(Trouble::Lost),
                Ok(count) => self.data.extend_from_slice(&chunk[..count]),
                Err(e) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {
                    if limit.is_some_and(|limit| started.elapsed() >= limit) {
                        return Err(Trouble::Unreachable);
                    }
                    waiting();
                }
                Err(e) if e.kind() == ErrorKind::Interrupted => {}
                Err(_) => return Err(Trouble::Lost),
            }
        }
    }
}
