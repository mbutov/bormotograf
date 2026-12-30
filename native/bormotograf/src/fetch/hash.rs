//! Контрольные суммы файлов: sha256 и сумма git, которой Hugging Face отмечает файлы вне LFS.

use std::fs::File;
use std::io::Read;
use std::path::Path;

use sha1::Digest;

use super::meter::Meter;

const BLOCK: usize = 1 << 20;

/// Сумма файла; текст - только шестнадцатеричные цифры, он же - имя файла в кэше.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum Hash {
    Sha256(String),
    /// sha1 от "blob РАЗМЕР\0" и содержимого.
    GitBlob(String),
}

impl Hash {
    /// Вид суммы - по длине.
    pub fn parse(text: &str) -> Option<Self> {
        if !text.bytes().all(|b| b.is_ascii_hexdigit()) {
            return None;
        }
        let text = text.to_ascii_lowercase();
        match text.len() {
            64 => Some(Self::Sha256(text)),
            40 => Some(Self::GitBlob(text)),
            _ => None,
        }
    }

    /// Сумма sha256 содержимого data.
    pub fn of(data: &[u8]) -> Self {
        Self::Sha256(hex(&sha2::Sha256::digest(data)))
    }

    pub fn text(&self) -> &str {
        match self {
            Self::Sha256(text) | Self::GitBlob(text) => text,
        }
    }

    /// У файла эта сумма.
    pub fn matches(&self, path: &Path, meter: &Meter) -> std::io::Result<bool> {
        let file = File::open(path)?;
        let found = match self {
            Self::Sha256(_) => digest(sha2::Sha256::new(), file, meter)?,
            Self::GitBlob(_) => {
                let mut hasher = sha1::Sha1::new();
                hasher.update(format!("blob {}\0", file.metadata()?.len()));
                digest(hasher, file, meter)?
            }
        };
        Ok(found == self.text())
    }
}

fn digest(mut hasher: impl Digest, mut file: File, meter: &Meter) -> std::io::Result<String> {
    let mut block = vec![0; BLOCK];
    loop {
        let read = file.read(&mut block)?;
        if read == 0 {
            break;
        }
        hasher.update(&block[..read]);
        meter.beat();
    }
    Ok(hex(&hasher.finalize()))
}

fn hex(sum: &[u8]) -> String {
    sum.iter().map(|byte| format!("{byte:02x}")).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn known_sums() {
        let path = std::env::temp_dir().join(format!("bormotograf-hash-{}", std::process::id()));
        std::fs::write(&path, b"hello\n").unwrap();
        let meter = Meter::default();
        // sha256sum и git hash-object
        for sum in [
            "5891b5b522d5df086d0ff0b110fbd9d21bb4fc7163af34d08286a2e846f6be03",
            "ce013625030ba8dba906f756967f9e9ca394464a",
        ] {
            assert!(Hash::parse(sum).unwrap().matches(&path, &meter).unwrap());
        }
        let other = Hash::parse(&"0".repeat(64)).unwrap();
        assert!(!other.matches(&path, &meter).unwrap());
        std::fs::remove_file(&path).unwrap();
    }

    #[test]
    fn only_hex() {
        assert!(Hash::parse("../../etc/passwd").is_none());
        assert!(Hash::parse(&"g".repeat(40)).is_none());
        assert!(Hash::parse("ab").is_none());
    }
}
