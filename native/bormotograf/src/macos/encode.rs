//! Картинки экрана - в H.264 системным кодировщиком (VideoToolbox), в этом же процессе: несжатый
//! экран 5K через stdout - сотни мегабайт в секунду.

use std::ptr::{self, NonNull};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::Sender;

use block2::RcBlock;
use objc2_core_foundation::{
    CFBoolean, CFData, CFDictionary, CFNumber, CFRetained, CFString, CFType,
};
use objc2_core_media::{
    CMSampleBuffer, CMTime, kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms,
    kCMSampleAttachmentKey_NotSync, kCMTimeInvalid, kCMVideoCodecType_H264,
};
use objc2_core_video::CVPixelBuffer;
use objc2_video_toolbox::{
    VTCompressionSession, VTEncodeInfoFlags, VTSessionSetProperty,
    kVTCompressionPropertyKey_AllowFrameReordering, kVTCompressionPropertyKey_AverageBitRate,
    kVTCompressionPropertyKey_ExpectedFrameRate,
    kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration, kVTCompressionPropertyKey_ProfileLevel,
    kVTCompressionPropertyKey_Quality, kVTCompressionPropertyKey_RealTime,
    kVTProfileLevel_H264_High_AutoLevel,
};

/// Отметки кадров - в микросекундах.
const TIMESCALE: i32 = 1_000_000;
/// Кадры отстоят не меньше чем на миллисекунду: точнее отметок в файле нет.
const APART: i64 = 1000;
/// Ключевой кадр - не реже: с него проигрыватель начинает после перемотки.
const KEY_FRAME_S: f64 = 10.0;
/// Качество VideoToolbox (0-1), похожее на crf 23 у x264, и шаг на единицу crf.
const MIDDLE_CRF: f64 = 23.0;
const MIDDLE_QUALITY: f64 = 0.65;
const QUALITY_STEP: f64 = 0.02;
/// Бит на пиксель при том же crf 23 - кодировщику, который не умеет держать качество (Intel).
const MIDDLE_BITS: f64 = 0.06;
/// На столько crf меньше - вдвое больше бит.
const CRF_PER_DOUBLE: f64 = 6.0;

/// Сжатый кадр.
pub struct Encoded {
    /// Секунды часов, по которым пришла картинка.
    pub time: f64,
    /// Есть у ключевого кадра: настройки H.264, содержимое avcC.
    pub config: Option<Vec<u8>>,
    pub data: Vec<u8>,
}

/// Кодировщик одного экрана: сжатые кадры идут в канал.
pub struct Encoder {
    session: CFRetained<VTCompressionSession>,
    output: Sender<Result<Encoded, String>>,
    /// Кадров отдано кодировщику и ещё не разобрано.
    pending: Arc<AtomicUsize>,
    /// Отметка последнего кадра, микросекунды: у следующего она должна быть больше.
    last: i64,
}

// SAFETY: сессией VideoToolbox можно пользоваться из любого потока, по одному за раз.
unsafe impl Send for Encoder {}

impl Encoder {
    pub fn new(
        (width, height): (usize, usize),
        fps: u32,
        crf: u32,
        output: Sender<Result<Encoded, String>>,
        pending: Arc<AtomicUsize>,
    ) -> Result<Self, String> {
        let size = |side: usize| i32::try_from(side).map_err(|e| e.to_string());
        let mut session = ptr::null_mut();
        // SAFETY: session - живая переменная; без обработчика кадры отдаёт блок, данный с картинкой.
        let code = unsafe {
            VTCompressionSession::create(
                None,
                size(width)?,
                size(height)?,
                kCMVideoCodecType_H264,
                None,
                None,
                None,
                None,
                ptr::null_mut(),
                NonNull::from(&mut session),
            )
        };
        let session = NonNull::new(session).filter(|_| code == 0);
        let session = session.ok_or(format!("кодировщик H.264 {width}x{height}: ошибка {code}"))?;
        // SAFETY: функция Create отдаёт свою ссылку, и она здесь одна.
        let session = unsafe { CFRetained::from_raw(session) };
        let encoder = Self {
            session,
            output,
            pending,
            last: 0,
        };
        encoder.set_up(width * height, fps, crf);
        Ok(encoder)
    }

    /// Свойства, которых этот кодировщик не знает, остаются у него по умолчанию.
    fn set_up(&self, pixels: usize, fps: u32, crf: u32) {
        // SAFETY: ключи и значение профиля - постоянные строки VideoToolbox, есть с macOS 10.8.
        unsafe {
            self.set(kVTCompressionPropertyKey_RealTime, CFBoolean::new(true));
            self.set(
                kVTCompressionPropertyKey_AllowFrameReordering,
                CFBoolean::new(false),
            );
            self.set(
                kVTCompressionPropertyKey_ProfileLevel,
                kVTProfileLevel_H264_High_AutoLevel,
            );
            self.set(
                kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration,
                &CFNumber::new_f64(KEY_FRAME_S),
            );
            self.set(
                kVTCompressionPropertyKey_ExpectedFrameRate,
                &CFNumber::new_f64(fps.into()),
            );
            let is_kept = self.set(
                kVTCompressionPropertyKey_Quality,
                &CFNumber::new_f64(quality(crf)),
            );
            if !is_kept {
                self.set(
                    kVTCompressionPropertyKey_AverageBitRate,
                    &CFNumber::new_f64(bit_rate(pixels, fps, crf)),
                );
            }
        }
    }

    fn set(&self, key: &CFString, value: &CFType) -> bool {
        // SAFETY: сессия жива; тип значения - тот, что описан у ключа (set_up).
        unsafe { VTSessionSetProperty(&self.session, key, Some(value)) == 0 }
    }

    /// Отдать картинку с отметкой time.
    pub fn push(&mut self, image: &CVPixelBuffer, time: f64) {
        // повтор последней картинки мог обогнать новую: она тогда сразу за ним
        self.last = ((time * f64::from(TIMESCALE)) as i64).max(self.last.saturating_add(APART));
        let output = self.output.clone();
        let pending = Arc::clone(&self.pending);
        let handler = RcBlock::new(
            move |status: i32, _: VTEncodeInfoFlags, sample: *mut CMSampleBuffer| {
                // SAFETY: sample - NULL или CMSampleBuffer, живой на время вызова.
                let sample = unsafe { sample.as_ref() };
                let encoded = match (status, sample) {
                    (0, Some(sample)) => unpacked(sample).ok_or("нет данных".to_owned()),
                    _ => Err(format!("ошибка {status}")),
                };
                let encoded = encoded.map_err(|e| format!("кадр H.264: {e}"));
                if output.send(encoded).is_err() {
                    pending.fetch_sub(1, Ordering::SeqCst); // разбирать больше некому
                }
            },
        );
        self.pending.fetch_add(1, Ordering::SeqCst);
        // SAFETY: картинка и сессия живы, блок кодировщик копирует себе; свойств у кадра нет.
        let code = unsafe {
            self.session.encode_frame_with_output_handler(
                image,
                CMTime::new(self.last, TIMESCALE),
                kCMTimeInvalid,
                None,
                ptr::null_mut(),
                RcBlock::as_ptr(&handler),
            )
        };
        if code != 0 {
            self.pending.fetch_sub(1, Ordering::SeqCst);
            let _ = self
                .output
                .send(Err(format!("кодировщик H.264: ошибка {code}")));
        }
    }

    /// Дождаться всех кадров.
    pub fn finish(&self) {
        // SAFETY: сессия жива; время без числа - "все кадры".
        unsafe { self.session.complete_frames(kCMTimeInvalid) };
    }
}

fn quality(crf: u32) -> f64 {
    (MIDDLE_QUALITY - (f64::from(crf) - MIDDLE_CRF) * QUALITY_STEP).clamp(0.1, 1.0)
}

/// Бит в секунду.
fn bit_rate(pixels: usize, fps: u32, crf: u32) -> f64 {
    let scale = ((MIDDLE_CRF - f64::from(crf)) / CRF_PER_DOUBLE).exp2();
    pixels as f64 * f64::from(fps) * MIDDLE_BITS * scale
}

fn unpacked(sample: &CMSampleBuffer) -> Option<Encoded> {
    // SAFETY: sample жив на время вызова, чтение отметки без побочных эффектов.
    let time = unsafe { sample.presentation_time_stamp().seconds() };
    let config = match is_key(sample) {
        true => Some(config(sample)?),
        false => None,
    };
    let data = data(sample)?;
    Some(Encoded { time, config, data })
}

/// Все кадры, кроме ключевых, помечены: одни они не показываются.
fn is_key(sample: &CMSampleBuffer) -> bool {
    // SAFETY: sample жив; массив - словарей с ключами-строками, так он описан в CoreMedia.
    let marks = unsafe { sample.sample_attachments_array(false) };
    let Some(marks) = marks else { return true };
    // SAFETY: см. выше.
    let marks = unsafe { marks.cast_unchecked::<CFDictionary<CFString, CFType>>() };
    let Some(marks) = marks.get(0) else {
        return true;
    };
    // SAFETY: постоянная строка CoreMedia.
    let not_sync = marks.get(unsafe { kCMSampleAttachmentKey_NotSync });
    !not_sync.is_some_and(|value| value.downcast_ref::<CFBoolean>().is_some_and(|x| x.value()))
}

fn config(sample: &CMSampleBuffer) -> Option<Vec<u8>> {
    // SAFETY: sample жив; ключ - постоянная строка CoreMedia, под ним словарь с ключами-строками.
    let atoms = unsafe {
        sample
            .format_description()?
            .extension(kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms)?
    };
    let atoms = atoms.downcast_ref::<CFDictionary>()?;
    // SAFETY: см. выше.
    let atoms = unsafe { atoms.cast_unchecked::<CFString, CFType>() };
    let config = atoms.get(&CFString::from_static_str("avcC"))?;
    Some(config.downcast_ref::<CFData>()?.to_vec())
}

/// Блоки NAL с длиной перед каждым - так их и хранит Matroska.
fn data(sample: &CMSampleBuffer) -> Option<Vec<u8>> {
    // SAFETY: sample жив; data вмещает ровно столько, сколько просят скопировать.
    unsafe {
        let buffer = sample.data_buffer()?;
        let mut data = vec![0u8; buffer.data_length()];
        let start = NonNull::new(data.as_mut_ptr())?.cast();
        (buffer.copy_data_bytes(0, data.len(), start) == 0).then_some(data)
    }
}

#[cfg(test)]
mod tests {
    use std::sync::mpsc::channel;

    use objc2_core_video::{
        CVPixelBufferCreate, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange, kCVReturnSuccess,
    };

    use super::*;

    fn picture(width: usize, height: usize) -> CFRetained<CVPixelBuffer> {
        let mut picture = ptr::null_mut();
        // SAFETY: picture - живая переменная, функция Create отдаёт в неё свою ссылку.
        unsafe {
            let code = CVPixelBufferCreate(
                None,
                width,
                height,
                kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                None,
                NonNull::from(&mut picture),
            );
            assert_eq!(code, kCVReturnSuccess);
            CFRetained::from_raw(NonNull::new(picture).unwrap())
        }
    }

    #[test]
    fn frames_in_order() {
        let (sender, frames) = channel();
        let pending = Arc::new(AtomicUsize::new(0));
        let mut encoder = Encoder::new((320, 240), 15, 23, sender, Arc::clone(&pending)).unwrap();
        let picture = picture(320, 240);
        // вторая отметка раньше первой
        for time in [100.0, 99.0, 101.5] {
            encoder.push(&picture, time);
        }
        encoder.finish();
        drop(encoder);
        let frames: Vec<Encoded> = frames.iter().map(Result::unwrap).collect();
        let times: Vec<f64> = frames.iter().map(|x| (x.time * 1000.0).round()).collect();
        assert_eq!(times, [100_000.0, 100_001.0, 101_500.0]);
        assert_eq!(pending.load(Ordering::SeqCst), 3); // уменьшает тот, кто разобрал
        let config = frames[0].config.as_ref().unwrap();
        assert_eq!((config[0], config[4] & 3), (1, 3)); // версия avcC и длина NAL в 4 байта
        assert!(frames[1].config.is_none());
        let first = u32::from_be_bytes(frames[0].data[..4].try_into().unwrap());
        assert!((first as usize) < frames[0].data.len());
    }

    #[test]
    fn crf_to_quality() {
        assert_eq!(quality(23), 0.65);
        assert!(quality(18) > 0.7 && quality(51) >= 0.1 && quality(0) <= 1.0);
        assert_eq!(bit_rate(100, 10, 17), 2.0 * bit_rate(100, 10, 23));
    }
}
