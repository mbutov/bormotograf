//! Начатые вызовы инструментов: их дожидаются, когда клиент закрыл stdin, и обрывают при выходе.

use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use tokio_util::sync::CancellationToken;

#[derive(Default)]
pub struct Calls(Mutex<Vec<Arc<Started>>>);

struct Started {
    tool: &'static str,
    /// Работу пора бросить: отменил клиент или вызов оборван.
    stopped: CancellationToken,
    /// Вызов оборван отсюда: клиент получает ответ с ошибкой, не дожидаясь конца работы.
    aborted: CancellationToken,
}

/// Начатый вызов; уронить - закончен.
pub struct Ticket {
    calls: Arc<Calls>,
    started: Arc<Started>,
}

impl Calls {
    /// cancelled - отмена клиентом.
    pub fn enter(self: &Arc<Self>, tool: &'static str, cancelled: &CancellationToken) -> Ticket {
        let started = Arc::new(Started {
            tool,
            stopped: cancelled.child_token(),
            aborted: CancellationToken::new(),
        });
        self.lock().push(Arc::clone(&started));
        Ticket {
            calls: Arc::clone(self),
            started,
        }
    }

    pub fn is_empty(&self) -> bool {
        self.lock().is_empty()
    }

    /// Оборвать вызовы инструмента tool, а без него - все.
    pub fn abort(&self, tool: Option<&str>) {
        for started in self.lock().iter() {
            if tool.is_none_or(|tool| tool == started.tool) {
                started.aborted.cancel();
                started.stopped.cancel();
            }
        }
    }

    fn lock(&self) -> MutexGuard<'_, Vec<Arc<Started>>> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl Ticket {
    pub fn stopped(&self) -> CancellationToken {
        self.started.stopped.clone()
    }

    pub fn aborted(&self) -> CancellationToken {
        self.started.aborted.clone()
    }
}

impl Drop for Ticket {
    fn drop(&mut self) {
        let mut calls = self.calls.lock();
        calls.retain(|started| !Arc::ptr_eq(started, &self.started));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn listen_aborted_and_others_wait() {
        let (calls, client) = (Arc::new(Calls::default()), CancellationToken::new());
        let listen = calls.enter("listen", &client);
        let check = calls.enter("check", &client);
        calls.abort(Some("listen"));
        assert!(listen.aborted().is_cancelled() && listen.stopped().is_cancelled());
        assert!(!check.aborted().is_cancelled() && !check.stopped().is_cancelled());
        // отменённому клиентом вызову ответ не нужен
        client.cancel();
        assert!(check.stopped().is_cancelled() && !check.aborted().is_cancelled());
        drop(listen);
        assert!(!calls.is_empty());
        drop(check);
        assert!(calls.is_empty());
    }
}
