//! Обмен с bormo: запросы - строкой с числом байтов или отсчётов и данными за ней, ответы так же.

use std::fmt::Display;
use std::io::{BufRead, Write};

/// Самая длинная фраза, отсчётов: защита от испорченного заголовка, а не ограничение.
const MAX_SAMPLES: usize = 1 << 28;
const SAMPLE_BYTES: usize = size_of::<f32>();

/// Следующая строка запроса; None - stdin закрыт.
pub fn read_line(input: &mut impl BufRead) -> Result<Option<String>, String> {
    let mut line = String::new();
    match input.read_line(&mut line).map_err(read_failed)? {
        0 => Ok(None),
        _ => Ok(Some(line)),
    }
}

/// Ровно size байтов.
pub fn read_bytes(input: &mut impl BufRead, size: usize) -> Result<Vec<u8>, String> {
    let mut bytes = vec![0; size];
    input.read_exact(&mut bytes).map_err(read_failed)?;
    Ok(bytes)
}

/// Следующий заголовок `ИМЯ N\n`: имя запроса и сколько данных за ним; None - stdin закрыт.
pub fn read_header(input: &mut impl BufRead) -> Result<Option<(String, usize)>, String> {
    let Some(line) = read_line(input)? else {
        return Ok(None);
    };
    let (name, size) = line
        .trim_end()
        .split_once(' ')
        .ok_or_else(|| wrong(&line))?;
    let size = size.parse().map_err(|_| wrong(&line))?;
    Ok(Some((name.to_string(), size)))
}

/// Следующая фраза запросом `ИМЯ N\n` и N отсчётов float32 (little-endian); None - stdin закрыт.
pub fn read_phrase(input: &mut impl BufRead, name: &str) -> Result<Option<Vec<f32>>, String> {
    match read_header(input)? {
        None => Ok(None),
        Some((found, count)) if found == name => read_samples(input, count).map(Some),
        Some((found, count)) => Err(wrong(&format!("{found} {count}"))),
    }
}

/// Ровно count отсчётов float32 (little-endian).
pub fn read_samples(input: &mut impl BufRead, count: usize) -> Result<Vec<f32>, String> {
    if count > MAX_SAMPLES {
        return Err(format!("слишком длинный звук, отсчётов: {count}"));
    }
    read_bytes(input, count * SAMPLE_BYTES).map(|bytes| samples(&bytes))
}

/// Отсчёты из байтов; неполный последний отбрасывается.
pub fn samples(bytes: &[u8]) -> Vec<f32> {
    let (whole, _) = bytes.as_chunks::<SAMPLE_BYTES>();
    whole.iter().map(|x| f32::from_le_bytes(*x)).collect()
}

/// Модель загружена: `ready ЧИСЛО`.
pub fn write_ready(output: &mut impl Write, value: impl Display) -> Result<(), String> {
    write(output, format!("ready {value}\n").as_bytes())
}

/// `ИМЯ N` и N отсчётов.
pub fn write_samples(output: &mut impl Write, name: &str, found: &[f32]) -> Result<(), String> {
    let mut bytes = format!("{name} {}\n", found.len()).into_bytes();
    bytes.extend(found.iter().flat_map(|x| x.to_le_bytes()));
    write(output, &bytes)
}

/// `text N` и N байтов UTF-8.
pub fn write_text(output: &mut impl Write, text: &str) -> Result<(), String> {
    write(output, format!("text {}\n{text}", text.len()).as_bytes())
}

/// Запрос не выполнен, можно присылать следующий.
pub fn write_error(output: &mut impl Write, reason: &str) -> Result<(), String> {
    write(
        output,
        format!("error {}\n", reason.replace('\n', " ")).as_bytes(),
    )
}

/// Ответ целиком и сразу: bormo его ждёт.
pub fn write(output: &mut impl Write, bytes: &[u8]) -> Result<(), String> {
    output
        .write_all(bytes)
        .and_then(|()| output.flush())
        .map_err(|e| format!("запись stdout: {e}"))
}

pub fn wrong(line: &str) -> String {
    format!("непонятный запрос {:?}", line.trim_end())
}

fn read_failed(error: std::io::Error) -> String {
    format!("чтение stdin: {error}")
}

/// Запрос `ИМЯ N` со звуком - для тестов команд.
#[cfg(test)]
pub fn request(name: &str, samples: &[f32]) -> Vec<u8> {
    let mut bytes = Vec::new();
    write_samples(&mut bytes, name, samples).unwrap();
    bytes
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn phrases_until_stdin_closes() {
        let input = [request("phrase", &[0.5, -1.0]), request("phrase", &[])].concat();
        let mut input = input.as_slice();
        assert_eq!(read_phrase(&mut input, "phrase"), Ok(Some(vec![0.5, -1.0])));
        assert_eq!(read_phrase(&mut input, "phrase"), Ok(Some(vec![])));
        assert_eq!(read_phrase(&mut input, "phrase"), Ok(None));
    }

    #[test]
    fn broken_phrases() {
        for input in [
            "say 1\nabcd",
            "phrase\n",
            "phrases 1\nabcd",
            "phrase -1\n",
            "phrase 2\nabcd",
            "phrase 99999999999\n",
        ] {
            assert!(
                read_phrase(&mut input.as_bytes(), "phrase").is_err(),
                "{input}"
            );
        }
    }
}
