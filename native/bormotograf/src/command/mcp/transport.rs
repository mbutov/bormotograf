//! stdin и stdout клиента: закрытый stdin обрывает связь не раньше, чем отвечены запросы (#245).
//!
//! Сам rmcp ждёт начатые вызовы после конца ввода только несколько секунд, а клиент, который
//! записал запросы и закрыл stdin (сценарий, `bormo mcp < запросы`), ждёт ответа на каждый.

use std::collections::HashSet;
use std::sync::Arc;
use std::time::Duration;

use rmcp::RoleServer;
use rmcp::model::{ClientNotification, JsonRpcMessage, RequestId};
use rmcp::service::{RxJsonRpcMessage, TxJsonRpcMessage};
use rmcp::transport::Transport;
use tokio::time::Instant;

use super::calls::Calls;

/// Клиент закрыл stdin: столько ждать начатые вызовы.
const FINISH: Duration = Duration::from_secs(30);
const STEP: Duration = Duration::from_millis(20);
/// Микрофон не остаётся открытым для того, кто ушёл.
const LISTEN: &str = "listen";

pub struct Patient<T> {
    inner: T,
    calls: Arc<Calls>,
    /// Запросы без ответа.
    asked: HashSet<RequestId>,
    limit: Duration,
    /// Ввод закончился: не позже этого срока закончить и связь.
    deadline: Option<Instant>,
}

impl<T> Patient<T> {
    pub fn new(inner: T, calls: Arc<Calls>) -> Self {
        Self {
            inner,
            calls,
            asked: HashSet::new(),
            limit: FINISH,
            deadline: None,
        }
    }

    fn note_received(&mut self, message: &RxJsonRpcMessage<RoleServer>) {
        match message {
            JsonRpcMessage::Request(request) => {
                self.asked.insert(request.id.clone());
            }
            JsonRpcMessage::Notification(sent) => {
                // на отменённый запрос ответа не будет
                if let ClientNotification::CancelledNotification(cancelled) = &sent.notification
                    && let Some(id) = &cancelled.params.request_id
                {
                    self.asked.remove(id);
                }
            }
            _ => {}
        }
    }

    fn note_sent(&mut self, message: &TxJsonRpcMessage<RoleServer>) {
        let answered = match message {
            JsonRpcMessage::Response(response) => Some(&response.id),
            JsonRpcMessage::Error(error) => error.id.as_ref(),
            _ => None,
        };
        if let Some(id) = answered {
            self.asked.remove(id);
        }
    }

    /// Дождаться ответов на все запросы, но не дольше срока: что не закончено - оборвать.
    async fn finish(&mut self) {
        let limit = self.limit;
        let deadline = *self.deadline.get_or_insert_with(|| Instant::now() + limit);
        while !self.asked.is_empty() && Instant::now() < deadline {
            self.calls.abort(Some(LISTEN));
            tokio::time::sleep(STEP).await;
        }
        self.calls.abort(None);
    }
}

impl<T: Transport<RoleServer>> Transport<RoleServer> for Patient<T> {
    type Error = T::Error;

    fn send(
        &mut self,
        message: TxJsonRpcMessage<RoleServer>,
    ) -> impl Future<Output = Result<(), Self::Error>> + Send + 'static {
        self.note_sent(&message);
        self.inner.send(message)
    }

    /// Ожидание могут прервать и начать снова: всё его состояние - в полях.
    async fn receive(&mut self) -> Option<RxJsonRpcMessage<RoleServer>> {
        if self.deadline.is_none()
            && let Some(message) = self.inner.receive().await
        {
            self.note_received(&message);
            return Some(message);
        }
        self.finish().await;
        None
    }

    async fn close(&mut self) -> Result<(), Self::Error> {
        self.inner.close().await
    }
}

#[cfg(test)]
mod tests {
    use std::collections::VecDeque;

    use serde_json::{Value, json};
    use tokio_util::sync::CancellationToken;

    use super::*;

    /// Клиент, который отправил messages и закрыл stdin.
    struct Gone(VecDeque<Value>);

    impl Transport<RoleServer> for Gone {
        type Error = std::io::Error;

        fn send(
            &mut self,
            _message: TxJsonRpcMessage<RoleServer>,
        ) -> impl Future<Output = Result<(), Self::Error>> + Send + 'static {
            std::future::ready(Ok(()))
        }

        async fn receive(&mut self) -> Option<RxJsonRpcMessage<RoleServer>> {
            let message = self.0.pop_front()?;
            Some(serde_json::from_value(message).unwrap())
        }

        async fn close(&mut self) -> Result<(), Self::Error> {
            Ok(())
        }
    }

    fn call(id: u32) -> Value {
        json!({"jsonrpc": "2.0", "id": id, "method": "tools/call", "params": {"name": "check"}})
    }

    /// Принять все сообщения клиента и вернуть, сколько потом ждали и оборван ли вызов check.
    fn finish(messages: Vec<Value>, answered: Option<u32>) -> (Duration, bool) {
        let mut runtime = tokio::runtime::Builder::new_current_thread();
        runtime.enable_all().build().unwrap().block_on(async move {
            let calls = Arc::new(Calls::default());
            let check = calls.enter("check", &CancellationToken::new());
            let count = messages.len();
            let mut transport = Patient::new(Gone(messages.into()), calls);
            transport.limit = Duration::from_millis(200);
            for _ in 0..count {
                assert!(transport.receive().await.is_some());
            }
            if let Some(id) = answered {
                let answer = json!({"jsonrpc": "2.0", "id": id, "result": {"tools": []}});
                let answer = serde_json::from_value(answer).unwrap();
                transport.send(answer).await.unwrap();
            }
            let started = std::time::Instant::now();
            assert!(transport.receive().await.is_none());
            (started.elapsed(), check.aborted().is_cancelled())
        })
    }

    /// Зависший вызов ждут не дольше срока, отвеченных и отменённых не ждут (#245).
    #[test]
    fn waits_only_for_unanswered() {
        let limit = Duration::from_millis(200);
        let cancel = json!({"jsonrpc": "2.0", "method": "notifications/cancelled",
            "params": {"requestId": 1}});
        let (waited, is_aborted) = finish(vec![call(1), call(2)], Some(2));
        assert!(waited >= limit && is_aborted, "{waited:?}");
        assert!(finish(vec![call(1)], Some(1)).0 < limit);
        assert!(finish(vec![call(1), cancel], None).0 < limit);
    }
}
