//! Голос: синтез, распознавание и отпечатки голоса через библиотеку sherpa-onnx, подавитель эха
//! (#233, #234).
//!
//! Каждая команда загружает модель один раз и отвечает на запросы, пока открыт stdin:
//!
//! * `synth` - текст вслух голосом Piper (synth.rs);
//! * `recognize` - слова фразы (recognize.rs) и файла целиком (recording/mod.rs);
//! * `voiceprint` - отпечаток голоса (voiceprint.rs).
//!
//! Без модели, но с тем же обменом - `echo`: микрофон без звука динамиков (echo.rs).
//!
//! Библиотеку помощник загружает при запуске (sherpa/mod.rs): в ней espeak-ng под GPL, и
//! в помощник она не входит.

mod chunks;
pub mod echo;
pub mod exchange;
mod noise;
pub mod options;
pub mod recognize;
pub mod recording;
mod sherpa;
mod split;
pub mod synth;
pub mod voiceprint;
