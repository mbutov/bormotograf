//! Микрофон выключен, пока звучит подсказка агента (`say --mute-mic`).
//!
//! На звонке без наушников подсказку из динамиков слышит микрофон, а с ним и собеседники.
//! Выключается микрофон в системе, а не в приложении звонка, и после фразы возвращается в прежнее
//! состояние: выключенный пользователем остаётся выключенным.

use std::time::Duration;

use super::marks::{Kind, Mark};
use super::{Microphone, Remote};

/// После фразы: отражения в комнате ещё доходят до микрофона.
const TAIL: Duration = Duration::from_millis(400);

/// Микрофон выключен нами; уронить, не вызвав `end`, - вернёт его тот, кто найдёт отметку.
pub struct Muted {
    microphone: Microphone,
    mark: Mark,
}

/// Выключить микрофон; None - его уже выключил пользователь, так и оставить.
pub fn mute(mic: Option<&str>, remote: Option<&Remote>) -> Result<Option<Muted>, String> {
    let (microphone, muted) = Microphone::asked(mic, remote, "muted").map_err(|e| {
        format!("не удалось узнать, включён ли микрофон, - его не трогаю, фраза звучит с ним: {e}")
    })?;
    if muted == true {
        return Ok(None);
    }
    let failed =
        |e: String| format!("не удалось выключить микрофон, фраза звучит с включённым: {e}");
    let back = microphone.command(&["unmute", &microphone.id]);
    // сначала отметка, потом выключение: упадём между ними - микрофон останется включённым
    let mark = back.and_then(|back| Mark::new(Kind::Mute, &microphone.label(), &back));
    let mark = mark.map_err(failed)?;
    if let Err(problem) = microphone.ask(&["mute", &microphone.id]) {
        // ответа могли не дождаться, а микрофон - выключиться
        let _ = microphone.ask(&["unmute", &microphone.id]);
        // оставшаяся отметка позже включила бы микрофон, который пользователь выключил сам
        mark.forget();
        return Err(failed(problem));
    }
    Ok(Some(Muted { microphone, mark }))
}

impl Muted {
    /// Фраза кончилась: включить.
    pub fn end(self) -> Result<(), String> {
        std::thread::sleep(TAIL);
        let id = &self.microphone.id;
        self.microphone.insist(&["unmute", id]).map_err(|e| {
            format!("не удалось включить микрофон после фразы, он остался выключенным: {e}")
        })?;
        self.mark.forget();
        Ok(())
    }
}
