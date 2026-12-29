//! Голос: синтез, распознавание и отпечатки голоса через библиотеку sherpa-onnx (#233, #234).
//!
//! Каждая команда загружает модель один раз и отвечает на запросы, пока открыт stdin:
//!
//! * `synth` - текст вслух голосом Piper (synth.rs);
//! * `recognize` - слова фразы (recognize.rs);
//! * `split` - где в записи речь (split.rs);
//! * `voiceprint` - отпечаток голоса (voiceprint.rs).
//!
//! Библиотеку помощник загружает при запуске (sherpa/mod.rs): в ней espeak-ng под GPL, и
//! в помощник она не входит.

mod chunks;
mod exchange;
mod noise;
mod options;
pub mod recognize;
mod sherpa;
pub mod split;
pub mod synth;
pub mod voiceprint;
