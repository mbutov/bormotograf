//! Порт на 127.0.0.1, доступный только процессам этого же пользователя.

use std::io::Write;
use std::net::{Ipv4Addr, SocketAddr, TcpListener};

use windows::Win32::Foundation::{CloseHandle, ERROR_INSUFFICIENT_BUFFER, HANDLE};
use windows::Win32::NetworkManagement::IpHelper::{
    GetExtendedTcpTable, MIB_TCPROW_OWNER_PID, TCP_TABLE_OWNER_PID_ALL,
};
use windows::Win32::Networking::WinSock::AF_INET;
use windows::Win32::Security::{EqualSid, GetTokenInformation, TOKEN_QUERY, TOKEN_USER, TokenUser};
use windows::Win32::System::Threading::{
    OpenProcess, OpenProcessToken, PROCESS_QUERY_LIMITED_INFORMATION,
};

use crate::terminal::note;

pub struct Listener {
    pub url: String,
    listener: TcpListener,
}

impl Listener {
    pub fn new() -> std::io::Result<Self> {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0))?;
        listener.set_nonblocking(true)?;
        Ok(Self {
            url: format!("tcp://{}", listener.local_addr()?),
            listener,
        })
    }

    /// None - подключился чужой процесс, ему отказано.
    pub fn accept(&self) -> std::io::Result<Option<Box<dyn Write>>> {
        let (connection, peer) = self.listener.accept()?;
        if !is_own(peer, self.listener.local_addr()?) {
            note("# к звуку записи пытался подключиться чужой процесс, отказано");
            return Ok(None);
        }
        connection.set_nonblocking(false)?;
        Ok(Some(Box::new(connection)))
    }
}

/// Соединение from - to открыл процесс этого пользователя.
fn is_own(from: SocketAddr, to: SocketAddr) -> bool {
    let users =
        connection_pid(from.port(), to.port()).map(|pid| (user(pid), user(std::process::id())));
    match users {
        Some((Some(theirs), Some(own))) => theirs.is_same(&own),
        _ => false,
    }
}

/// Процесс, открывший соединение с порта from на to.
fn connection_pid(from: u16, to: u16) -> Option<u32> {
    let mut size = 0;
    let mut table: Vec<u32> = Vec::new();
    loop {
        let place = (!table.is_empty()).then(|| table.as_mut_ptr().cast());
        // SAFETY: по place есть size байт (в первый раз места нет, и size - 0), size - живая
        // локальная переменная.
        let code = unsafe {
            GetExtendedTcpTable(
                place,
                &mut size,
                false,
                AF_INET.0.into(),
                TCP_TABLE_OWNER_PID_ALL,
                0,
            )
        };
        match code {
            0 => break,
            // соединения появляются и между двумя вызовами
            code if code == ERROR_INSUFFICIENT_BUFFER.0 => {
                table = vec![0; (size as usize).div_ceil(size_of::<u32>())];
                size = (table.len() * size_of::<u32>()) as u32;
            }
            _ => return None,
        }
    }
    let (count, rows) = table.split_first()?;
    // SAFETY: за числом строк лежат сами строки - структуры из чисел u32, их count; места, занятого
    // ими, не меньше: столько написала система.
    let rows = unsafe {
        std::slice::from_raw_parts(
            rows.as_ptr().cast::<MIB_TCPROW_OWNER_PID>(),
            *count as usize,
        )
    };
    // порт - в младших двух байтах, порядок сетевой
    let port = |stored: u32| u16::from_be(stored as u16);
    let row = rows
        .iter()
        .find(|row| (port(row.dwLocalPort), port(row.dwRemotePort)) == (from, to))?;
    Some(row.dwOwningPid)
}

/// Пользователь процесса: TOKEN_USER и SID за ним.
struct User(Vec<u64>);

impl User {
    fn is_same(&self, other: &Self) -> bool {
        // SAFETY: в обоих буферах - TOKEN_USER, заполненный системой; его SID лежит там же.
        unsafe { EqualSid(self.token().User.Sid, other.token().User.Sid).is_ok() }
    }

    fn token(&self) -> &TOKEN_USER {
        // SAFETY: буфер заполнен GetTokenInformation(TokenUser) и выровнен на 8 байт.
        unsafe { &*self.0.as_ptr().cast() }
    }
}

/// None - не узнать: чужой процесс без прав администратора не открыть.
fn user(pid: u32) -> Option<User> {
    // SAFETY: оба описателя открыты здесь же и закрываются по одному разу.
    unsafe {
        let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
        let mut token = HANDLE::default();
        let opened = OpenProcessToken(process, TOKEN_QUERY, &mut token);
        let _ = CloseHandle(process);
        opened.ok()?;
        let user = token_user(token);
        let _ = CloseHandle(token);
        user
    }
}

fn token_user(token: HANDLE) -> Option<User> {
    let mut size = 0;
    // SAFETY: без места функция только сообщает размер в живую локальную переменную.
    let _ = unsafe { GetTokenInformation(token, TokenUser, None, 0, &mut size) };
    let mut buffer = vec![0_u64; (size as usize).div_ceil(size_of::<u64>())];
    let place = Some(buffer.as_mut_ptr().cast());
    // SAFETY: в буфере не меньше size байт.
    unsafe { GetTokenInformation(token, TokenUser, place, size, &mut size) }.ok()?;
    (size as usize >= size_of::<TOKEN_USER>()).then_some(User(buffer))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpStream;

    #[test]
    fn own_connection_known() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let connection = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (from, to) = (
            connection.local_addr().unwrap(),
            connection.peer_addr().unwrap(),
        );
        assert_eq!(
            connection_pid(from.port(), to.port()),
            Some(std::process::id())
        );
        assert!(is_own(from, to));
        assert_eq!(connection_pid(1, 2), None);
        assert!(user(4).is_none()); // System
    }
}
