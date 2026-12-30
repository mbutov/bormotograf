//! Экран без ffmpeg: ScreenCaptureKit (macOS 12.3+), #113.
//!
//! Один экран - один поток SCStream: картинки NV12 (420v, видео-диапазон) с курсором, не чаще --fps.
//! Новую ScreenCaptureKit отдаёт только при изменении экрана, поэтому у каждой своя отметка времени, а
//! последняя повторяется, пока экран неподвижен: видео длится вместе со звуком. Картинки сразу
//! сжимаются (encode.rs), а основной поток пишет сжатое в stdout блоками (blocks.rs). Кадры, за
//! которыми stdout не успевает, пропускаются до сжатия. Фреймворк связан слабо (build.rs): в macOS до
//! 12.3 помощник запускается, а `supports screen` отвечает "нет".

use std::ffi::c_void;
use std::io::Write;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel, sync_channel};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use block2::RcBlock;
use dispatch2::DispatchQueue;
use objc2::rc::Retained;
use objc2::runtime::{AnyClass, NSObject, NSObjectProtocol, ProtocolObject};
use objc2::{AnyThread, DefinedClass, define_class, msg_send};
use objc2_core_foundation::CFRetained;
use objc2_core_media::{CMSampleBuffer, CMTime};
use objc2_core_video::{CVPixelBuffer, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange};
use objc2_foundation::{NSArray, NSError};
use objc2_screen_capture_kit::{
    SCContentFilter, SCShareableContent, SCStream, SCStreamConfiguration, SCStreamDelegate,
    SCStreamOutput, SCStreamOutputType,
};

use super::blocks::{Block, CONFIG, FRAME, KEY_FRAME, host_clock};
use super::encode::{Encoded, Encoder};
use crate::ScreenOptions;
use crate::command::record::Screen;
use crate::stream::watch_stdin;

/// Кадров в работе: больше - stdout не успевает, новые пропускаются.
const QUEUE_FRAMES: usize = 4;
/// Неподвижный экран повторяется с таким промежутком.
const REPEAT_S: f64 = 1.0;
/// Ответа ScreenCaptureKit ждать столько (запрос разрешения может висеть дольше - тогда ошибка).
const ANSWER_S: u64 = 120;

type CGDirectDisplayID = u32;

#[link(name = "CoreGraphics", kind = "framework")]
unsafe extern "C" {
    fn CGGetActiveDisplayList(max: u32, displays: *mut CGDirectDisplayID, count: *mut u32) -> i32;
    fn CGDisplayCopyDisplayMode(display: CGDirectDisplayID) -> *mut c_void;
    fn CGDisplayModeGetPixelWidth(mode: *mut c_void) -> usize;
    fn CGDisplayModeGetPixelHeight(mode: *mut c_void) -> usize;
    fn CGDisplayModeRelease(mode: *mut c_void);
}

/// Есть ли ScreenCaptureKit (macOS 12.3+): класс SCStream загружен.
pub fn supported() -> bool {
    AnyClass::get(c"SCStream").is_some()
}

/// Номера активных экранов; первый - основной.
fn active() -> Result<Vec<CGDirectDisplayID>, String> {
    let mut ids = [0u32; 16];
    let mut count = 0u32;
    // SAFETY: ids вмещает max = ids.len() номеров, count - живая переменная.
    let code = unsafe { CGGetActiveDisplayList(ids.len() as u32, ids.as_mut_ptr(), &mut count) };
    match code {
        0 => Ok(ids[..count as usize].to_vec()),
        _ => Err(format!("список экранов: ошибка {code}")),
    }
}

/// Размер в пикселях, а не в точках: на Retina он вдвое больше.
fn size(id: CGDirectDisplayID) -> Option<(usize, usize)> {
    // SAFETY: CGDisplayCopyDisplayMode принимает любой номер экрана, для чужого вернёт NULL; иначе
    // режим - наша ссылка, освобождается один раз, после чтения.
    unsafe {
        let mode = CGDisplayCopyDisplayMode(id);
        if mode.is_null() {
            return None;
        }
        let size = (
            CGDisplayModeGetPixelWidth(mode),
            CGDisplayModeGetPixelHeight(mode),
        );
        CGDisplayModeRelease(mode);
        Some(size)
    }
}

/// Экраны для записи; имя - номер в списке активных, место на рабочем столе здесь не нужно.
pub fn displays() -> Result<Vec<Screen>, String> {
    let sizes = active()?.into_iter().map(size).enumerate();
    let screens = sizes.filter_map(|(at, size)| {
        let (width, height) = size?;
        Some(Screen {
            name: at.to_string(),
            width: u32::try_from(width).ok()?,
            height: u32::try_from(height).ok()?,
            x: 0,
            y: 0,
        })
    });
    Ok(screens.collect())
}

type Output = Sender<Result<Encoded, String>>;

struct Ivars {
    state: Mutex<State>,
    output: Output,
    pending: Arc<AtomicUsize>,
    skipped: AtomicU64,
}

struct State {
    encoder: Encoder,
    /// Последняя картинка экрана и когда она ушла в кодировщик.
    last: Option<(CFRetained<CVPixelBuffer>, f64)>,
}

// SAFETY: картинку после ScreenCaptureKit никто не меняет, читает её один поток за раз - под замком.
unsafe impl Send for State {}

define_class!(
    // SAFETY: NSObject не требует ничего от подклассов, Drop у класса нет.
    #[unsafe(super(NSObject))]
    #[name = "BormoScreenOutput"]
    #[ivars = Ivars]
    struct Listener;

    // SAFETY: NSObjectProtocol не требует от класса ничего сверх NSObject.
    unsafe impl NSObjectProtocol for Listener {}

    // SAFETY: методы ниже совпадают с селекторами протокола SCStreamOutput по типам аргументов.
    unsafe impl SCStreamOutput for Listener {
        #[unsafe(method(stream:didOutputSampleBuffer:ofType:))]
        fn did_output(
            &self,
            _stream: &SCStream,
            sample: &CMSampleBuffer,
            kind: SCStreamOutputType,
        ) {
            if kind != SCStreamOutputType::Screen {
                return;
            }
            // кадры без изменений (idle) приходят без картинки
            // SAFETY: sample - живой CMSampleBuffer на время вызова обработчика.
            let Some(image) = (unsafe { sample.image_buffer() }) else {
                return;
            };
            // SAFETY: sample жив на время вызова; presentation_time_stamp без побочных эффектов.
            let time = unsafe { sample.presentation_time_stamp().seconds() };
            self.push(image, time);
        }
    }

    // SAFETY: метод ниже совпадает с селектором протокола SCStreamDelegate по типам аргументов.
    unsafe impl SCStreamDelegate for Listener {
        #[unsafe(method(stream:didStopWithError:))]
        fn did_stop(&self, _stream: &SCStream, error: &NSError) {
            let _ = self
                .ivars()
                .output
                .send(Err(error.localizedDescription().to_string()));
        }
    }
);

impl Listener {
    fn new(encoder: Encoder, output: Output, pending: Arc<AtomicUsize>) -> Retained<Self> {
        let this = Self::alloc().set_ivars(Ivars {
            state: Mutex::new(State {
                encoder,
                last: None,
            }),
            output,
            pending,
            skipped: AtomicU64::new(0),
        });
        // SAFETY: this - только что выделенный объект с ivars; init суперкласса NSObject возвращает
        // его же.
        unsafe { msg_send![super(this), init] }
    }

    /// Картинка экрана - в кодировщик.
    fn push(&self, image: CFRetained<CVPixelBuffer>, time: f64) {
        let mut state = self
            .ivars()
            .state
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        let is_behind = self.ivars().pending.load(Ordering::SeqCst) >= QUEUE_FRAMES;
        match is_behind {
            true => {
                self.ivars().skipped.fetch_add(1, Ordering::Relaxed);
            }
            false => state.encoder.push(&image, time),
        }
        // пропущенную покажет повтор
        state.last = Some((image, host_clock()));
    }

    /// Повторить картинку, если экран неподвижен уже wait секунд.
    fn repeat(&self, wait: f64) {
        let mut state = self
            .ivars()
            .state
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        let State { encoder, last } = &mut *state;
        let now = host_clock();
        if let Some((image, pushed)) = last
            && now - *pushed >= wait
        {
            encoder.push(image, now);
            *pushed = now;
        }
    }

    /// Повторить картинку до самого конца и дождаться кодировщика.
    fn finish(&self) {
        self.repeat(0.0);
        let state = self
            .ivars()
            .state
            .lock()
            .unwrap_or_else(PoisonError::into_inner);
        state.encoder.finish();
    }
}

/// Ответ обработчика завершения (блок) - в канал; ждать его не дольше ANSWER_S.
fn answer<T>(receiver: &Receiver<Result<T, String>>, what: &str) -> Result<T, String> {
    receiver
        .recv_timeout(Duration::from_secs(ANSWER_S))
        .map_err(|_| format!("{what}: нет ответа ScreenCaptureKit (ждёт разрешения?)"))?
}

/// Ошибка NSError из обработчика или None.
fn error_text(error: *mut NSError) -> Option<String> {
    // SAFETY: error - NULL или NSError, живой на время вызова обработчика.
    unsafe { error.as_ref() }.map(|e| e.localizedDescription().to_string())
}

struct Content(Retained<SCShareableContent>);
// SAFETY: SCShareableContent - неизменяемый снимок, передаётся в основной поток один раз.
unsafe impl Send for Content {}

fn shareable_content() -> Result<Retained<SCShareableContent>, String> {
    let (sender, receiver) = sync_channel(1);
    let handler = RcBlock::new(
        move |content: *mut SCShareableContent, error: *mut NSError| {
            // SAFETY: content - NULL или SCShareableContent, живой на время вызова обработчика;
            // retain берёт свою ссылку.
            let result = match (unsafe { Retained::retain(content) }, error_text(error)) {
                (Some(content), _) => Ok(Content(content)),
                (None, Some(error)) => Err(error),
                (None, None) => Err("пусто".into()),
            };
            let _ = sender.try_send(result);
        },
    );
    // SAFETY: handler живёт, пока ждём ответа (answer), а блок ScreenCaptureKit копирует себе.
    unsafe { SCShareableContent::getShareableContentWithCompletionHandler(&handler) };
    answer(&receiver, "список экранов ScreenCaptureKit")
        .map(|content| content.0)
        .map_err(|e| format!("{e} - дано ли приложению Бормотограф разрешение на запись экрана?"))
}

pub fn run(options: &ScreenOptions) -> Result<(), String> {
    let closed = watch_stdin();
    if !supported() {
        return Err("запись экрана помощником - только с macOS 12.3 (ScreenCaptureKit)".into());
    }
    let asked = options.display;
    let ids = active()?;
    let count = ids.len();
    let id = ids
        .get(asked)
        .ok_or_else(|| format!("нет экрана {asked}, экранов: {count}"))?;
    let own = || size(*id).ok_or_else(|| format!("экран {asked}: нет режима (дисплей спит?)"));
    // H.264 с цветом 4:2:0 требует чётных размеров: теряется не больше пикселя
    let (width, height) = options.size.map_or_else(own, Ok)?;
    let (width, height) = (width / 2 * 2, height / 2 * 2);
    let content = shareable_content()?;
    // SAFETY: content - живой SCShareableContent.
    let displays = unsafe { content.displays() };
    let target = displays
        .iter()
        // SAFETY: d - живой SCDisplay из списка content.
        .find(|d| unsafe { d.displayID() } == *id)
        .ok_or_else(|| format!("экран {asked}: ScreenCaptureKit его не видит"))?;

    // SAFETY: alloc и init - пара Objective-C; target и пустой список окон живы на время вызова.
    let filter = unsafe {
        SCContentFilter::initWithDisplay_excludingWindows(
            SCContentFilter::alloc(),
            &target,
            &NSArray::new(),
        )
    };
    // SAFETY: new - обычный конструктор SCStreamConfiguration.
    let config = unsafe { SCStreamConfiguration::new() };
    // SAFETY: config - живой SCStreamConfiguration, сеттеры принимают значения своих типов.
    unsafe {
        config.setWidth(width);
        config.setHeight(height);
        config.setPixelFormat(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange);
        config.setMinimumFrameInterval(CMTime::new(1, options.fps as i32));
        config.setShowsCursor(options.cursor);
        config.setQueueDepth(5);
    }

    let (output, frames) = channel();
    let pending = Arc::new(AtomicUsize::new(0));
    let encoder = Encoder::new(
        (width, height),
        options.fps,
        options.crf,
        output.clone(),
        Arc::clone(&pending),
    )?;
    let listener = Listener::new(encoder, output, Arc::clone(&pending));
    // SAFETY: alloc и init - пара Objective-C; filter, config и listener живы на время вызова, поток
    // держит свои ссылки.
    let stream = unsafe {
        SCStream::initWithFilter_configuration_delegate(
            SCStream::alloc(),
            &filter,
            &config,
            Some(ProtocolObject::from_ref(&*listener)),
        )
    };
    let queue = DispatchQueue::new("io.github.mbutov.bormotograf.screen", None);
    // SAFETY: listener реализует SCStreamOutput и живёт до конца run, дольше потока; queue -
    // последовательная очередь.
    unsafe {
        stream.addStreamOutput_type_sampleHandlerQueue_error(
            ProtocolObject::from_ref(&*listener),
            SCStreamOutputType::Screen,
            Some(&queue),
        )
    }
    .map_err(|e| format!("поток экрана: {}", e.localizedDescription()))?;

    let (started, start_answer) = sync_channel(1);
    let handler = RcBlock::new(move |error: *mut NSError| {
        let _ = started.try_send(error_text(error).map_or(Ok(()), Err));
    });
    // SAFETY: handler копируется блоком; stream жив.
    unsafe { stream.startCaptureWithCompletionHandler(Some(&handler)) };
    answer(&start_answer, "запуск записи экрана").map_err(|e| {
        format!("{e} - дано ли приложению Бормотограф разрешение на запись экрана?")
    })?;
    eprintln!(
        "# помощник: экран {asked} через ScreenCaptureKit, {width}x{height}, до {} кадров/с",
        options.fps
    );

    let mut blocks = Blocks {
        frames: &frames,
        pending: &pending,
        config: Vec::new(),
    };
    let result = blocks.write_until(&closed, || listener.repeat(REPEAT_S));
    let (stopped, stop_answer) = sync_channel::<()>(1);
    let handler = RcBlock::new(move |_error: *mut NSError| {
        let _ = stopped.try_send(());
    });
    // SAFETY: handler копируется блоком; stream жив.
    unsafe { stream.stopCaptureWithCompletionHandler(Some(&handler)) };
    let _ = stop_answer.recv_timeout(Duration::from_secs(2));
    if result.is_ok() {
        listener.finish();
        blocks.write_ready();
    }
    let skipped = listener.ivars().skipped.load(Ordering::Relaxed);
    if skipped > 0 {
        eprintln!("# помощник: пропущено {skipped} кадров экрана - запись не успевала");
    }
    result
}

/// Сжатые кадры - в stdout.
struct Blocks<'a> {
    frames: &'a Receiver<Result<Encoded, String>>,
    pending: &'a AtomicUsize,
    /// Последние записанные настройки.
    config: Vec<u8>,
}

impl Blocks<'_> {
    /// Писать, пока открыт stdin и читают stdout; repeat зовётся, пока кадров нет.
    fn write_until(&mut self, closed: &AtomicBool, repeat: impl Fn()) -> Result<(), String> {
        while !closed.load(Ordering::SeqCst) {
            match self.frames.recv_timeout(Duration::from_millis(100)) {
                Ok(frame) => {
                    let frame = frame.map_err(|e| format!("запись экрана прервана: {e}"))?;
                    if self.write(&frame).is_err() {
                        return Ok(()); // stdout закрыт: запись кончилась
                    }
                }
                Err(RecvTimeoutError::Timeout) => repeat(),
                Err(RecvTimeoutError::Disconnected) => return Ok(()),
            }
        }
        Ok(())
    }

    /// Записать всё, что уже сжато.
    fn write_ready(&mut self) {
        while let Ok(Ok(frame)) = self.frames.try_recv() {
            if self.write(&frame).is_err() {
                break;
            }
        }
    }

    fn write(&mut self, frame: &Encoded) -> std::io::Result<()> {
        self.pending.fetch_sub(1, Ordering::SeqCst);
        let mut out = std::io::stdout().lock();
        let kind = match &frame.config {
            Some(config) => {
                if *config != self.config {
                    Block::write(CONFIG, frame.time, config, &mut out)?;
                    self.config.clone_from(config);
                }
                KEY_FRAME
            }
            None => FRAME,
        };
        Block::write(kind, frame.time, &frame.data, &mut out)?;
        out.flush()
    }
}
