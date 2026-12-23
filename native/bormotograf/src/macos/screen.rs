//! Экран без ffmpeg: ScreenCaptureKit (macOS 12.3+), #113.
//!
//! Один экран - один поток SCStream: кадры NV12 (420v, видео-диапазон) в
//! настоящем разрешении экрана, с курсором, не чаще --fps. Новый кадр
//! ScreenCaptureKit отдаёт только при изменении экрана, поэтому у каждого кадра
//! своя отметка времени. Кадры приходят в очередь dispatch и через канал
//! уходят в основной поток, а он пишет их в stdout:
//!
//! * заголовок 16 байт, little-endian: ширина u32, высота u32, время f64 -
//!   секунды часов хоста (mach_absolute_time, в Python -
//!   `time.clock_gettime(time.CLOCK_UPTIME_RAW)`);
//! * плоскость яркости ширина x высота байт, затем плоскость цвета (UV
//!   через один) ширина x высота / 2 байт, строки без выравнивания.
//!
//! stdout не успевает - лишние кадры отбрасываются (у видео это допустимо,
//! в отличие от звука). Фреймворк связан слабо (build.rs): в macOS до 12.3
//! помощник запускается, а `supports screen` отвечает "нет".

use std::ffi::c_void;
use std::io::Write;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError, SyncSender, TrySendError, sync_channel};
use std::time::Duration;

use block2::RcBlock;
use dispatch2::DispatchQueue;
use objc2::rc::Retained;
use objc2::runtime::{AnyClass, NSObject, NSObjectProtocol, ProtocolObject};
use objc2::{AnyThread, DefinedClass, define_class, msg_send};
use objc2_core_media::{CMSampleBuffer, CMTime};
use objc2_core_video::{
    CVPixelBuffer, CVPixelBufferGetBaseAddressOfPlane, CVPixelBufferGetBytesPerRowOfPlane,
    CVPixelBufferGetHeightOfPlane, CVPixelBufferGetPlaneCount, CVPixelBufferGetWidthOfPlane,
    CVPixelBufferLockBaseAddress, CVPixelBufferLockFlags, CVPixelBufferUnlockBaseAddress,
    kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
};
use objc2_foundation::{NSArray, NSError};
use objc2_screen_capture_kit::{
    SCContentFilter, SCShareableContent, SCStream, SCStreamConfiguration, SCStreamDelegate,
    SCStreamOutput, SCStreamOutputType,
};

use crate::ScreenOptions;
use crate::stream::watch_stdin;

/// Кадров в канале к основному потоку: больше - stdout не успевает, кадр отбрасывается.
const QUEUE_FRAMES: usize = 3;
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

/// Экран по номеру в списке активных (как у bormo record и avfoundation): id и размер в пикселях.
fn display(index: usize) -> Result<(CGDirectDisplayID, usize, usize), String> {
    let mut ids = [0u32; 16];
    let mut count = 0u32;
    // SAFETY: ids вмещает max = ids.len() номеров, count - живая переменная.
    let code = unsafe { CGGetActiveDisplayList(ids.len() as u32, ids.as_mut_ptr(), &mut count) };
    if code != 0 {
        return Err(format!("список экранов: ошибка {code}"));
    }
    let id = *ids[..count as usize]
        .get(index)
        .ok_or_else(|| format!("нет экрана {index}, экранов: {count}"))?;
    // SAFETY: CGDisplayCopyDisplayMode принимает любой номер экрана, для чужого вернёт NULL
    // (проверено ниже).
    let mode = unsafe { CGDisplayCopyDisplayMode(id) };
    if mode.is_null() {
        return Err(format!("экран {index}: нет режима (дисплей спит?)"));
    }
    // SAFETY: mode - не NULL режим из CGDisplayCopyDisplayMode, освобождается ниже, после чтения.
    let size = unsafe {
        (
            CGDisplayModeGetPixelWidth(mode),
            CGDisplayModeGetPixelHeight(mode),
        )
    };
    // SAFETY: mode получен Copy-функцией (наша ссылка) и освобождается один раз.
    unsafe { CGDisplayModeRelease(mode) };
    Ok((id, size.0, size.1))
}

enum Message {
    Frame(Vec<u8>),
    Stopped(String),
}

struct Ivars {
    sender: SyncSender<Message>,
    dropped: AtomicU64,
}

define_class!(
    // SAFETY: NSObject не требует ничего от подклассов, Drop у класса нет.
    #[unsafe(super(NSObject))]
    #[name = "BormoScreenOutput"]
    #[ivars = Ivars]
    struct Output;

    // SAFETY: NSObjectProtocol не требует от класса ничего сверх NSObject.
    unsafe impl NSObjectProtocol for Output {}

    // SAFETY: методы ниже совпадают с селекторами протокола SCStreamOutput по типам аргументов.
    unsafe impl SCStreamOutput for Output {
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
            let Some(frame) = copy_frame(&image, time) else {
                return;
            };
            match self.ivars().sender.try_send(Message::Frame(frame)) {
                Err(TrySendError::Full(_)) => {
                    self.ivars().dropped.fetch_add(1, Ordering::Relaxed);
                }
                Ok(()) | Err(TrySendError::Disconnected(_)) => {}
            }
        }
    }

    // SAFETY: метод ниже совпадает с селектором протокола SCStreamDelegate по типам аргументов.
    unsafe impl SCStreamDelegate for Output {
        #[unsafe(method(stream:didStopWithError:))]
        fn did_stop(&self, _stream: &SCStream, error: &NSError) {
            let _ = self
                .ivars()
                .sender
                .send(Message::Stopped(error.localizedDescription().to_string()));
        }
    }
);

impl Output {
    fn new(sender: SyncSender<Message>) -> Retained<Self> {
        let this = Self::alloc().set_ivars(Ivars {
            sender,
            dropped: AtomicU64::new(0),
        });
        // SAFETY: this - только что выделенный объект с ivars; init суперкласса NSObject возвращает
        // его же.
        unsafe { msg_send![super(this), init] }
    }
}

/// Кадр NV12 в формате stdout (заголовок и две плоскости без выравнивания строк).
fn copy_frame(image: &CVPixelBuffer, time: f64) -> Option<Vec<u8>> {
    if CVPixelBufferGetPlaneCount(image) != 2 {
        return None;
    }
    let width = CVPixelBufferGetWidthOfPlane(image, 0);
    let height = CVPixelBufferGetHeightOfPlane(image, 0);
    let mut frame = Vec::with_capacity(16 + width * height * 3 / 2);
    frame.extend_from_slice(&(width as u32).to_le_bytes());
    frame.extend_from_slice(&(height as u32).to_le_bytes());
    frame.extend_from_slice(&time.to_le_bytes());
    // SAFETY: image - живой CVPixelBuffer; блокировка только для чтения снимается ниже на каждом
    // выходе.
    if unsafe { CVPixelBufferLockBaseAddress(image, CVPixelBufferLockFlags::ReadOnly) } != 0 {
        return None;
    }
    for plane in 0..2 {
        let base = CVPixelBufferGetBaseAddressOfPlane(image, plane) as *const u8;
        let stride = CVPixelBufferGetBytesPerRowOfPlane(image, plane);
        let rows = CVPixelBufferGetHeightOfPlane(image, plane);
        // у плоскости цвета пары UV: в байтах строка той же ширины, что у яркости
        let row_bytes = CVPixelBufferGetWidthOfPlane(image, plane) * if plane == 0 { 1 } else { 2 };
        if base.is_null() || row_bytes > stride {
            // SAFETY: базовый адрес заблокирован выше этим же флагом.
            unsafe { CVPixelBufferUnlockBaseAddress(image, CVPixelBufferLockFlags::ReadOnly) };
            return None;
        }
        for row in 0..rows {
            // SAFETY: плоскость заблокирована, base не NULL; строка row начинается с base + row *
            // stride, а row_bytes <= stride (проверено), строк rows - высота плоскости.
            let line = unsafe { std::slice::from_raw_parts(base.add(row * stride), row_bytes) };
            frame.extend_from_slice(line);
        }
    }
    // SAFETY: снимается блокировка, взятая выше тем же флагом.
    unsafe { CVPixelBufferUnlockBaseAddress(image, CVPixelBufferLockFlags::ReadOnly) };
    Some(frame)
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
    let (id, width, height) = display(options.display)?;
    let content = shareable_content()?;
    // SAFETY: content - живой SCShareableContent.
    let displays = unsafe { content.displays() };
    let target = displays
        .iter()
        // SAFETY: d - живой SCDisplay из списка content.
        .find(|d| unsafe { d.displayID() } == id)
        .ok_or_else(|| format!("экран {}: ScreenCaptureKit его не видит", options.display))?;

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
    // x264 с 4:2:0 требует чётных размеров: теряется не больше пикселя
    let (width, height) = (width / 2 * 2, height / 2 * 2);
    // SAFETY: config - живой SCStreamConfiguration, сеттеры принимают значения своих типов.
    unsafe {
        config.setWidth(width);
        config.setHeight(height);
        config.setPixelFormat(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange);
        config.setMinimumFrameInterval(CMTime::new(1, options.fps as i32));
        config.setShowsCursor(options.cursor);
        config.setQueueDepth(5);
    }

    let (sender, frames) = sync_channel(QUEUE_FRAMES);
    let output = Output::new(sender);
    // SAFETY: alloc и init - пара Objective-C; filter, config и output живы на время вызова, поток
    // держит свои ссылки.
    let stream = unsafe {
        SCStream::initWithFilter_configuration_delegate(
            SCStream::alloc(),
            &filter,
            &config,
            Some(ProtocolObject::from_ref(&*output)),
        )
    };
    let queue = DispatchQueue::new("io.github.mbutov.bormotograf.screen", None);
    // SAFETY: output реализует SCStreamOutput и живёт до конца run, дольше потока; queue -
    // последовательная очередь.
    unsafe {
        stream.addStreamOutput_type_sampleHandlerQueue_error(
            ProtocolObject::from_ref(&*output),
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
        "# помощник: экран {} через ScreenCaptureKit, {width}x{height}, до {} кадров/с",
        options.display, options.fps
    );

    let result = pump_frames(&frames, &closed);
    let (stopped, stop_answer) = sync_channel::<()>(1);
    let handler = RcBlock::new(move |_error: *mut NSError| {
        let _ = stopped.try_send(());
    });
    // SAFETY: handler копируется блоком; stream жив.
    unsafe { stream.stopCaptureWithCompletionHandler(Some(&handler)) };
    let _ = stop_answer.recv_timeout(Duration::from_secs(2));
    let dropped = output.ivars().dropped.load(Ordering::Relaxed);
    if dropped > 0 {
        eprintln!("# помощник: отброшено {dropped} кадров экрана - stdout не успевал");
    }
    result
}

/// Кадры из канала - в stdout, пока открыт stdin и читают stdout.
fn pump_frames(
    frames: &Receiver<Message>,
    closed: &std::sync::atomic::AtomicBool,
) -> Result<(), String> {
    let mut out = std::io::stdout().lock();
    while !closed.load(Ordering::SeqCst) {
        match frames.recv_timeout(Duration::from_millis(100)) {
            Ok(Message::Frame(frame)) => {
                if out.write_all(&frame).and_then(|()| out.flush()).is_err() {
                    return Ok(()); // stdout закрыт: запись кончилась
                }
            }
            Ok(Message::Stopped(error)) => return Err(format!("запись экрана прервана: {error}")),
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => return Ok(()),
        }
    }
    Ok(())
}
