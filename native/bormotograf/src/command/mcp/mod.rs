//! `bormo mcp`: MCP-сервер по stdio (#236).
//!
//! Агенты, которые подключают инструменты по MCP (Claude Desktop, Claude Code, Cursor, Codex, VS Code
//! и другие), получают озвучку, распознавание микрофона, звонков и файлов без командной строки.
//! Протокол ведёт официальный SDK (rmcp), здесь - инструменты. Каждый выполняет отдельный процесс
//! `bormo ...`, модели держит фоновый процесс.

mod arguments;
mod call;
mod calls;
mod files;
mod instructions;
mod server;
mod stream;
mod talk;
mod tools;
mod transport;
mod work;

use std::process::ExitCode;
use std::sync::{Arc, LazyLock};

use rmcp::model::{
    CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock, ErrorData,
    Implementation, ListToolsResult, PaginatedRequestParams, ServerCapabilities, ServerConfig,
};
use rmcp::service::{RequestContext, ServerInitializeError};
use rmcp::transport::async_rw::AsyncRwTransport;
use rmcp::{RoleServer, ServerHandler, ServiceExt};
use serde_json::{Map, Value};

use arguments::Arguments;
use call::{Call, Refusal};
use server::Server;
use tools::Tool;
use transport::Patient;

use crate::entry::Entry;
use crate::process;

const NAME: &str = "bormotograf";
const TITLE: &str = "Бормотограф";
const SITE: &str = "https://mbutov.github.io/bormotograf/";
/// Так кончает работу команда bormo, упавшая не по вине пользователя (failure.rs, #166).
const FAILED: &str = "ошибка bormo записана";
const REPORT_HINT: &str = "это ошибка bormo, она записана в журнал ошибок: предложите \
    пользователю сообщить о ней - инструмент report даст файл отчёта и ссылку на форму задачи";

static TOOLS: LazyLock<Vec<Tool>> = LazyLock::new(tools::all);

/// Отвечать на запросы из stdin, пока клиент его не закроет.
pub fn run(entry: &'static Entry) -> Result<ExitCode, String> {
    let server = Arc::new(Server::new(entry));
    let stopped = Arc::clone(&server);
    // клиент завершил сервер сигналом: микрофон не остаётся открытым
    process::on_stop(move || {
        stopped.close();
        std::process::exit(0);
    });
    let idle = Arc::clone(&server);
    std::thread::spawn(move || idle.close_idle_microphone());
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|e| e.to_string())?;
    let served = runtime.block_on(serve(&server));
    server.close();
    runtime.shutdown_background(); // чтение stdin не прервать
    served.map(|()| ExitCode::SUCCESS)
}

async fn serve(server: &Arc<Server>) -> Result<(), String> {
    let (stdin, stdout) = rmcp::transport::stdio();
    let streams = AsyncRwTransport::new_server(stdin, stdout);
    let transport = Patient::new(streams, Arc::clone(&server.calls));
    let handler = Handler {
        server: Arc::clone(server),
    };
    match handler.serve(transport).await {
        Ok(running) => {
            running.waiting().await.map_err(|e| e.to_string())?;
            Ok(())
        }
        // клиент закрыл stdin, ничего не спросив
        Err(ServerInitializeError::ConnectionClosed(_)) => Ok(()),
        Err(e) => Err(format!("bormo mcp: {e}")),
    }
}

struct Handler {
    server: Arc<Server>,
}

impl ServerHandler for Handler {
    fn get_info(&self) -> ServerConfig {
        let mut about = Implementation::new(NAME, &self.server.entry.version);
        about.title = Some(TITLE.into());
        about.website_url = Some(SITE.into());
        let capabilities = ServerCapabilities::builder().enable_tools().build();
        ServerConfig::new(capabilities)
            .with_server_info(about)
            .with_instructions(instructions::TEXT)
    }

    async fn list_tools(
        &self,
        _request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        let described = TOOLS.iter().map(Tool::described).collect();
        let tools = serde_json::from_value(described);
        let tools = tools.map_err(|e| ErrorData::internal_error(e.to_string(), None))?;
        Ok(ListToolsResult::with_all_items(tools))
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let Some(tool) = TOOLS.iter().find(|tool| tool.name == request.name) else {
            let unknown = format!("Unknown tool: {}", request.name);
            return Err(ErrorData::invalid_params(unknown, None));
        };
        let ticket = self.server.calls.enter(tool.name, &context.ct);
        let aborted = ticket.aborted();
        let call = Call::new(&context, ticket.stopped());
        let server = Arc::clone(&self.server);
        let work = tokio::task::spawn_blocking(move || {
            let _ticket = ticket; // вызов закончен, когда закончена работа, а не когда отвечен
            perform(&server, &call, tool, request.arguments.unwrap_or_default())
        });
        let done = match aborted.run_until_cancelled(work).await {
            Some(Ok(done)) => done,
            Some(Err(e)) => Err(Refusal::Failed(e.to_string())),
            None => Err(Refusal::Failed(format!(
                "{} прерван: клиент закрыл stdin. Держите его открытым до ответа",
                tool.name
            ))),
        };
        Ok(answer(done).into())
    }
}

fn perform(
    server: &Server,
    call: &Call,
    tool: &Tool,
    given: Map<String, Value>,
) -> Result<String, Refusal> {
    let given = Arguments::check(tool, given)?;
    (tool.run)(server, call, &given)
}

fn answer(done: Result<String, Refusal>) -> CallToolResult {
    match done {
        Ok(text) => CallToolResult::success(vec![ContentBlock::text(text)]),
        Err(Refusal::Failed(reason)) if reason.contains(FAILED) => {
            CallToolResult::error(vec![ContentBlock::text(format!("{reason}\n{REPORT_HINT}"))])
        }
        Err(Refusal::Failed(reason)) => CallToolResult::error(vec![ContentBlock::text(reason)]),
        // клиент отменил вызов: rmcp этот ответ не отправит
        Err(Refusal::Cancelled) => CallToolResult::error(Vec::new()),
    }
}
