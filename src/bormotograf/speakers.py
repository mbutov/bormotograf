"""Разметка записи по говорящим и справочник голосов.

`bormo transcribe --speakers` делит запись на говорящих (сегментация
pyannote + отпечатки голоса CAM++, всё через sherpa-onnx), приписывает каждой
фразе того, кто звучал дольше всех на её отрезке, и подписывает знакомых по
справочнику. Остальные - "Говорящий N".

`bormo name ФАЙЛ "Говорящий 1=Имя"` подставляет имена в расшифровку и
запоминает голоса: в следующих записях эти люди подписываются сами.

Отпечатки голосов - биометрия: лежат только в <кэш моделей>/voices, наружу не
выводятся. `bormo voices --forget Имя` удаляет человека из справочника.
"""

import json
import re
from pathlib import Path

import numpy as np

from . import models, stt

MIN_TURN_S = 1.5  # отпечаток - по отрезкам не короче
MAX_TURNS = 40
# Порог близости к справочнику и отрыв от второго кандидата (калибровка на 75
# записях рабочих созвонов).
THRESHOLD = 0.6
MARGIN = 0.05
LINE = re.compile(r"^\[(?P<t>[\d:]+)\] (?:(?P<who>[^:\[\]]{1,60}?): )?(?P<text>.*)$")


def diarize(samples, speakers=0, threshold=0.9):
    """Кто когда говорил: [(начало, конец, номер)]."""
    import sherpa_onnx

    threads = stt.threads()
    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(models.segmentation())),
            num_threads=threads,
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(models.embedding()), num_threads=threads),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=speakers or -1, threshold=threshold),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )
    result = sherpa_onnx.OfflineSpeakerDiarization(config).process(samples).sort_by_start_time()
    return [(s.start, s.end, s.speaker) for s in result]


def voiceprints(turns, samples):
    """Средний нормированный отпечаток каждого говорящего по длинным отрезкам."""
    import sherpa_onnx

    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(models.embedding()), num_threads=stt.threads())
    )
    spans = {}
    for start, end, speaker in turns:
        spans.setdefault(speaker, []).append((start, end))
    prints = {}
    for speaker, items in spans.items():
        longest = sorted((s for s in items if s[1] - s[0] >= MIN_TURN_S), key=lambda s: s[0] - s[1])[:MAX_TURNS]
        vectors = []
        for start, end in longest:
            stream = extractor.create_stream()
            stream.accept_waveform(stt.RATE, samples[int(start * stt.RATE):int(end * stt.RATE)])
            stream.input_finished()
            if extractor.is_ready(stream):
                v = np.array(extractor.compute(stream))
                vectors.append(v / (np.linalg.norm(v) or 1))
        if vectors:
            mean = np.mean(vectors, axis=0)
            prints[speaker] = {
                "seconds": round(sum(e - s for s, e in items), 1),
                "embedding": (mean / (np.linalg.norm(mean) or 1)).round(5).tolist(),
            }
    return prints


def speaker_for(start, end, turns):
    weight = {}
    for t_start, t_end, speaker in turns:
        overlap = min(end, t_end) - max(start, t_start)
        if overlap > 0:
            weight[speaker] = weight.get(speaker, 0) + overlap
    return max(weight, key=weight.get) if weight else None


def _reference_path():
    return models.voices() / "reference.json"


def load_reference():
    path = _reference_path()
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_reference(reference):
    _reference_path().write_text(json.dumps(reference, ensure_ascii=False), encoding="utf-8")


def match_reference(prints, reference):
    """Имя по справочнику: близость не ниже порога и отрыв от второго кандидата."""
    if not reference:
        return {}
    names = list(reference)
    matrix = np.array([np.mean(reference[n], axis=0) for n in names])
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    assigned, used = {}, set()
    for speaker, data in sorted(prints.items(), key=lambda kv: -kv[1]["seconds"]):
        scores = matrix @ np.array(data["embedding"])
        order = np.argsort(-scores)
        best = order[0]
        second = scores[order[1]] if len(order) > 1 else -1
        if scores[best] >= THRESHOLD and scores[best] - second >= MARGIN and names[best] not in used:
            assigned[speaker] = names[best]
            used.add(names[best])
    return assigned


def label(phrases, samples, key, speakers=0):
    """Подписать фразы [(начало, конец, текст)] говорящими.

    key - имя записи: под ним сохраняются её отпечатки для `bormo name`.
    Возвращает [(начало, кто, текст)].
    """
    turns = diarize(samples, speakers)
    prints = voiceprints(turns, samples)
    names = match_reference(prints, load_reference())
    numbers, out = {}, []
    for start, end, text in phrases:
        speaker = speaker_for(start, max(end, start + 0.5), turns)
        if speaker is None:
            who = "?"
        elif speaker in names:
            who = names[speaker]
        else:
            numbers.setdefault(speaker, len(numbers) + 1)
            who = f"Говорящий {numbers[speaker]}"
        out.append((start, who, text))
    labels = {sp: names.get(sp) or f"Говорящий {numbers.get(sp, '?')}" for sp in prints}
    (models.voices() / f"{key}.json").write_text(
        json.dumps({labels[sp]: data for sp, data in prints.items()}, ensure_ascii=False), encoding="utf-8"
    )
    return out


def show(path, examples=5):
    """Говорящие расшифровки: число реплик и примеры."""
    replies = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = LINE.match(line)
        if m and m["who"]:
            replies.setdefault(m["who"], []).append(f"[{m['t']}] {m['text']}")
    for who, items in sorted(replies.items(), key=lambda kv: -len(kv[1])):
        print(f"== {who}: реплик {len(items)}")
        for item in [i for i in items if len(i) > 40][:examples]:
            print(f"   {item[:200]}")


def name(path, pairs):
    """Подставить имена ("Говорящий 1=Имя") и запомнить голоса."""
    path = Path(path)
    mapping = {}
    for pair in pairs:
        old, _, new = pair.partition("=")
        if not new.strip():
            raise SystemExit(f"нужно 'Говорящий N=Имя': {pair}")
        mapping[old.strip()] = new.strip()
    text = path.read_text(encoding="utf-8")
    for old, new in mapping.items():
        text = re.sub(rf"^(\[[\d:]+\] ){re.escape(old)}: ", rf"\g<1>{new}: ", text, flags=re.M)
    path.write_text(text, encoding="utf-8")
    voices_file = models.voices() / f"{path.stem}.json"
    remembered = 0
    if voices_file.exists():
        voices = json.loads(voices_file.read_text(encoding="utf-8"))
        reference = load_reference()
        for old, new in mapping.items():
            if old in voices:
                reference.setdefault(new, []).append(voices[old]["embedding"])
                voices[new] = voices.pop(old)
                remembered += 1
        save_reference(reference)
        voices_file.write_text(json.dumps(voices, ensure_ascii=False), encoding="utf-8")
    print(f"имена подставлены: {len(mapping)}, голосов запомнено: {remembered}")


def list_voices(forget=None):
    reference = load_reference()
    if forget:
        if forget not in reference:
            raise SystemExit(f"в справочнике нет '{forget}'")
        del reference[forget]
        save_reference(reference)
        for file in models.voices().glob("*.json"):
            if file.name == "reference.json":
                continue
            data = json.loads(file.read_text(encoding="utf-8"))
            if data.pop(forget, None) is not None:
                file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        print(f"'{forget}' удалён из справочника")
        return
    if not reference:
        print("справочник голосов пуст: имена появятся после `bormo name`")
    for person, vectors in sorted(reference.items()):
        print(f"{person}: записей {len(vectors)}")
