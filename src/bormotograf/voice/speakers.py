"""Разметка записи по говорящим и справочник голосов.

`bormo transcribe --speakers` считает отпечаток голоса (CAM++ через
sherpa-onnx) для каждой распознанной фразы и группирует фразы по близости
отпечатков: одна группа - один говорящий. Знакомых подписывает по
справочнику, остальные - "Говорящий N".

Группировка фраз, а не отдельная разметка звука: каждая фраза bormo и так
получает одного говорящего. На созвонах с 16 участниками (10 записей, эталон по
содержанию) это 0.94 верно отнесённой речи против 0.86 у разметки pyannote, и
в 19 раз быстрее.

Человек, который говорит мало (короткий статус на дейли), не набирает своей группы и
попадает в группу похожего голоса, а с ней - и под чужое имя. Поэтому каждое
выступление (фразы одной группы подряд) ещё раз сверяется со справочником целиком:
явно ближе к другому знакомому - подписывается им.

`bormo name ФАЙЛ "Говорящий 1=Имя"` подставляет имена в расшифровку и
запоминает голоса: в следующих записях эти люди подписываются сами.

Отпечатки голосов - биометрия: лежат только в <кэш моделей>/voices, наружу не
выводятся. `bormo voices --forget Имя` удаляет человека из справочника.
Отпечатки всех говорящих отдельной записи (voices/records/<расшифровка>.json) нужны,
только пока им подбирают имена: через KEEP_DAYS дней без изменений они
удаляются, справочник (reference.json) остаётся.
"""

import json
import re
import time
from pathlib import Path

import numpy as np

from ..core import models
from . import stt

# Подобрано на записях созвонов (см. выше): фразы от CORE_S секунд образуют группы,
# короче - присоединяются к ближайшей группе; группы сливаются, пока средняя
# близость их фраз не ниже GROUP_THRESHOLD.
CORE_S = 2.0
MIN_EMBED_S = 1.0
GROUP_THRESHOLD = 0.5
# Порог близости к справочнику и отрыв от второго кандидата: на тех же записях
# 0.78 речи подписано верно, 0.04 ошибочно.
THRESHOLD = 0.6
MARGIN = 0.05
# Выступление от TURN_S секунд в группе со знакомым именем подписывается другим знакомым, если
# оно ближе к нему (не ниже THRESHOLD) с отрывом TURN_MARGIN от имени группы. На дейли, где
# двоих с похожими голосами склеивало в одну группу, это исправило все такие выступления; на
# записях с эталоном (см. выше) ошибочно подписанной речи не прибавилось.
TURN_S = 2.0
TURN_MARGIN = 0.03
# столько дней хранятся отпечатки говорящих отдельной записи для `bormo name`
KEEP_DAYS = 30
LINE = re.compile(r"^\[(?P<t>[\d:]+)\] (?:(?P<who>[^:\[\]]{1,60}?): )?(?P<text>.*)$")


def extractor():
    """Модель отпечатков голоса (CAM++)."""
    import sherpa_onnx

    return sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(models.embedding()), num_threads=stt.threads())
    )


def embed(model, samples):
    """Нормированный отпечаток голоса одного куска звука; слишком короткий - нули."""
    stream = model.create_stream()
    stream.accept_waveform(stt.RATE, np.asarray(samples, dtype=np.float32))
    stream.input_finished()
    if not model.is_ready(stream):
        return np.zeros(model.dim, dtype=np.float32)
    v = np.array(model.compute(stream), dtype=np.float32)
    return v / (np.linalg.norm(v) or 1)


def embeddings(phrases, samples):
    """Нормированный отпечаток каждой фразы; короткие - по окну MIN_EMBED_S вокруг середины."""
    model = extractor()
    vectors = np.zeros((len(phrases), model.dim), dtype=np.float32)
    for i, (start, end, *_rest) in enumerate(phrases):
        if end - start < MIN_EMBED_S:
            middle = (start + end) / 2
            start, end = max(0.0, middle - MIN_EMBED_S / 2), middle + MIN_EMBED_S / 2
        vectors[i] = embed(model, samples[int(start * stt.RATE):int(end * stt.RATE)])
    return vectors


def group(vectors, threshold=GROUP_THRESHOLD, count=0):
    """Агломеративная группировка (средняя связь, косинус): номер группы для каждой строки.

    Слияние, пока средняя близость групп не ниже threshold, а если задан
    count - пока групп больше count. Обновление по Лансу-Уильямсу.
    """
    n = len(vectors)
    if n == 0:
        return np.zeros(0, dtype=int)
    avg = (vectors @ vectors.T).astype(np.float64)
    np.fill_diagonal(avg, -np.inf)
    sizes = np.ones(n)
    members = {i: [i] for i in range(n)}
    while len(members) > 1:
        a, b = divmod(int(np.argmax(avg)), n)
        if (count and len(members) <= count) or (not count and avg[a, b] < threshold):
            break
        row = (sizes[a] * avg[a] + sizes[b] * avg[b]) / (sizes[a] + sizes[b])
        avg[a, :] = avg[:, a] = row
        avg[b, :] = avg[:, b] = -np.inf
        avg[a, a] = -np.inf
        sizes[a] += sizes[b]
        members[a] += members.pop(b)
    labels = np.zeros(n, dtype=int)
    for number, (_, idx) in enumerate(sorted(members.items(), key=lambda kv: -len(kv[1]))):
        labels[idx] = number
    return labels


def cluster(phrases, vectors, speakers=0):
    """Говорящий каждой фразы (None - нет отпечатка) и отпечатки говорящих {номер: {seconds, embedding}}."""
    duration = np.array([p[1] - p[0] for p in phrases])
    has = np.linalg.norm(vectors, axis=1) > 0
    core = np.where(has & (duration >= CORE_S))[0]
    if len(core) == 0:
        core = np.where(has)[0]
    labels = [None] * len(phrases)
    if len(core) == 0:
        return labels, {}
    for i, c in zip(core, group(vectors[core], count=speakers)):
        labels[i] = int(c)

    def centroid(c):
        idx = [i for i, x in enumerate(labels) if x == c]
        v = (vectors[idx] * duration[idx, None]).sum(axis=0)
        return v / (np.linalg.norm(v) or 1)

    numbers = sorted({x for x in labels if x is not None})
    centroids = np.array([centroid(c) for c in numbers])
    for i in np.where(has & (np.array(labels, dtype=object) == None))[0]:
        labels[i] = numbers[int(np.argmax(centroids @ vectors[i]))]
    prints = {}
    for c in numbers:
        idx = [i for i, x in enumerate(labels) if x == c]
        v = (vectors[idx] * duration[idx, None]).sum(axis=0)
        prints[c] = {"seconds": round(float(duration[idx].sum()), 1),
                     "embedding": (v / (np.linalg.norm(v) or 1)).round(5).tolist()}
    return labels, prints


def _reference_path():
    return models.voices() / "reference.json"


def _records():
    """Каталоги с отпечатками говорящих отдельных записей: свой и прежний (до 0.7.0 - рядом со справочником)."""
    folders = [models.voices() / "records", models.voices()]
    return [f for f in folders if f.is_dir()]


def _record_files():
    return [file for folder in _records() for file in folder.glob("*.json")
            if (folder.name, file.name) != ("voices", "reference.json") and file != _reference_path()]


def record_key(transcript):
    """Имя файла отпечатков для расшифровки: её имя и хеш полного пути.

    По одному имени записи с одинаковым названием в разных каталогах делили бы один файл,
    и bormo name запоминал бы под именем человека голос из другой записи.
    """
    import hashlib

    path = Path(transcript).resolve()
    return f"{path.stem}-{hashlib.sha1(str(path).encode('utf-8')).hexdigest()[:8]}"


def _record_path(key, create=False):
    """Файл отпечатков записи key (record_key). В своём каталоге: запись с именем "reference"
    не затирает справочник."""
    folder = models.voices() / "records"
    if create:
        folder.mkdir(exist_ok=True)
    path = folder / f"{key}.json"
    if create or path.exists():
        return path
    # расшифровку переместили или она сделана прежней версией (файл по одному имени)
    stem = key.rsplit("-", 1)[0]
    moved = sorted(folder.glob(f"{stem}-????????.json")) if folder.is_dir() else []
    for old in (*(moved if len(moved) == 1 else ()), folder / f"{stem}.json", models.voices() / f"{stem}.json"):
        if old.exists() and old != _reference_path():
            return old
    return path


def load_reference():
    path = _reference_path()
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_reference(reference):
    models.write_json(_reference_path(), reference, private=True)  # сбой посреди записи не портит справочник


def _reference_matrix(reference):
    """Имена справочника и нормированный средний отпечаток каждого."""
    names = list(reference)
    matrix = np.array([np.mean(reference[n], axis=0) for n in names])
    return names, matrix / np.linalg.norm(matrix, axis=1, keepdims=True)


def match_reference(prints, reference):
    """Имя по справочнику: близость не ниже порога и отрыв от второго кандидата."""
    if not reference:
        return {}
    names, matrix = _reference_matrix(reference)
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


def turn_names(phrases, vectors, labels, names, reference):
    """Имя каждой фразы: имя её группы или None, а у выступления, которое по справочнику
    явно ближе к другому знакомому, - его имя (см. TURN_S).

    Выступление - фразы одной группы подряд, фразы без отпечатка (группа None) его не прерывают.
    """
    who = [names.get(c) for c in labels]
    if not reference:
        return who
    people, matrix = _reference_matrix(reference)
    index = {person: k for k, person in enumerate(people)}
    order = [i for i in sorted(range(len(phrases)), key=lambda i: phrases[i][0]) if labels[i] is not None]
    start = 0
    while start < len(order):
        end = start + 1
        while end < len(order) and labels[order[end]] == labels[order[start]]:
            end += 1
        turn, start = order[start:end], end
        group_name = who[turn[0]]
        seconds = np.array([phrases[i][1] - phrases[i][0] for i in turn])
        if group_name is None or seconds.sum() < TURN_S:
            continue
        v = (vectors[turn] * seconds[:, None]).sum(axis=0)
        scores = matrix @ (v / (np.linalg.norm(v) or 1))
        best = int(np.argmax(scores))
        if (people[best] != group_name and scores[best] >= THRESHOLD
                and scores[best] - scores[index[group_name]] >= TURN_MARGIN):
            for i in turn:
                who[i] = people[best]
    return who


def label(phrases, samples, key, speakers=0):
    """Подписать фразы [(начало, конец, текст)] говорящими.

    key - имя файла отпечатков записи (record_key расшифровки): по нему их находит `bormo name`.
    speakers - число говорящих, если известно. Возвращает [(начало, кто, текст)].
    """
    vectors = embeddings(phrases, samples)
    labels, prints = cluster(phrases, vectors, speakers)
    reference = load_reference()
    names = match_reference(prints, reference)
    named = turn_names(phrases, vectors, labels, names, reference)
    numbers, out = {}, []
    for (start, _end, text), speaker, person in zip(phrases, labels, named):
        if speaker is None:
            who = "?"
        elif person:
            who = person
        else:
            numbers.setdefault(speaker, len(numbers) + 1)
            who = f"Говорящий {numbers[speaker]}"
        out.append((start, who, text))
    labels_of = {sp: names.get(sp) or f"Говорящий {numbers.get(sp, '?')}" for sp in prints}
    models.write_json(_record_path(key, create=True), {labels_of[sp]: data for sp, data in prints.items()},
                      private=True)
    forget_old_records()
    return out


def forget_old_records(days=KEEP_DAYS):
    """Удалить отпечатки говорящих записей, к которым не возвращались days дней."""
    cutoff = time.time() - days * 86400
    for file in _record_files():
        try:
            if file.stat().st_mtime < cutoff:
                file.unlink()
        except OSError:
            pass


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


STAMPED = re.compile(r"^\[\d{2}:\d{2}:\d{2}(?: [^\]]+)?\] ")  # строка расшифровки: [ЧЧ:ММ:СС] или [ЧЧ:ММ:СС кто]
LABEL = re.compile(r"[^:\[\]\r\n]{1,60}")  # метка говорящего в строке расшифровки: до ": ", без скобок


def is_transcript(path):
    """Расшифровка bormo: у неё есть отпечатки голосов, или каждая непустая строка - "[ЧЧ:ММ:СС] ...".

    Для MCP name: правка на месте не должна достаться любому текстовому файлу (#138).
    """
    path = Path(path)
    # отпечатки - только этой расшифровки (точный ключ): запасной поиск _record_path по одному имени
    # признал бы расшифровкой и чужой файл с тем же именем (#138)
    if (models.voices() / "records" / f"{record_key(path)}.json").exists():
        return True
    lines = [line for line in path.read_text(encoding="utf-8-sig").splitlines()
             if line.strip() and not line.startswith("== ")]  # "== путь" - заголовок файла при нескольких
    return bool(lines) and all(STAMPED.match(line) for line in lines)


def name(path, pairs):
    """Подставить имена ("Говорящий 1=Имя") и запомнить голоса."""
    path = Path(path)
    mapping = {}
    for pair in pairs:
        old, _, new = pair.partition("=")
        old, new = old.strip(), new.strip()
        if not new:
            raise SystemExit(f"нужно 'Говорящий N=Имя': {pair}")
        for label in (old, new):  # с ":" или переводом строки имя ломает разбор строк (#138)
            if not LABEL.fullmatch(label):
                raise SystemExit(f"имя - до 60 знаков, без двоеточия, квадратных скобок и переводов строки: {label!r}")
        mapping[old] = new
    replaced = dict.fromkeys(mapping, 0)

    def rename(m):  # все пары одним проходом: "А=Б" "Б=А" меняет местами, а не сливает
        who = m.group(2)
        if who not in mapping:
            return m.group(0)
        replaced[who] += 1
        return f"{m.group(1) or ''}{mapping[who]}: "

    text = re.sub(r"^(\[[\d:]+\] )?([^:\[\]]{1,60}?): ", rename, path.read_text(encoding="utf-8"), flags=re.M)
    voices_file = _record_path(record_key(path))
    voices = json.loads(voices_file.read_text(encoding="utf-8")) if voices_file.exists() else {}
    missing = [old for old in mapping if not replaced[old] and old not in voices]
    if missing:
        raise SystemExit(f"в {path.name} нет говорящих: {', '.join(missing)} (кто есть - bormo speakers {path})")
    path.write_text(text, encoding="utf-8")
    remembered = 0
    if voices:
        reference = load_reference()
        renamed = {}
        for old, new in mapping.items():
            if old not in voices:
                continue
            vector = voices[old]["embedding"]
            if vector in reference.get(old, ()):  # исправление имени: у прежнего человека этот голос убрать
                reference[old].remove(vector)
                if not reference[old]:
                    del reference[old]
            reference.setdefault(new, []).append(vector)
            renamed[old] = new
            remembered += 1
        save_reference(reference)
        voices = {renamed.get(label, label): data for label, data in voices.items()}
        models.write_json(voices_file, voices, private=True)
    print(f"имена подставлены: {len(mapping)}, реплик: {sum(replaced.values())}, голосов запомнено: {remembered}")


ADD_MIN_S = 10  # для отпечатка нужно хотя бы столько речи


def add_voice(person, path):
    """Запомнить голос человека по записи, где говорит только он.

    В записи `bormo record` берётся дорожка микрофона: это вы.
    """
    from . import audiofile

    titles = audiofile.track_titles(path)
    if not titles:  # без звука decode падал IndexError (#145)
        raise SystemExit(f"в файле {path} нет звука")
    samples = (audiofile.decode(path, titles.index(audiofile.MIC_TRACK)) if audiofile.MIC_TRACK in titles
               else audiofile.load(path))
    pieces = []
    seg = stt.Segmenter(lambda started, chunk: pieces.append(chunk))
    for i in range(0, len(samples) - stt.FRAME + 1, stt.FRAME):
        seg.push(samples[i:i + stt.FRAME])
    seg.flush()
    pieces = [p for p in pieces if len(p) >= MIN_EMBED_S * stt.RATE]
    seconds = sum(len(p) for p in pieces) / stt.RATE
    if seconds < ADD_MIN_S:
        raise SystemExit(f"в записи {seconds:.0f} с речи, нужно не меньше {ADD_MIN_S} с")
    model = extractor()
    v = sum(embed(model, p) * len(p) for p in pieces)
    reference = load_reference()
    reference.setdefault(person, []).append((v / (np.linalg.norm(v) or 1)).round(5).tolist())
    save_reference(reference)
    print(f"голос '{person}' запомнен: {seconds:.0f} с речи, записей у него {len(reference[person])}")


def list_voices(forget=None):
    reference = load_reference()
    if forget:
        if forget not in reference:
            raise SystemExit(f"в справочнике нет '{forget}'")
        del reference[forget]
        save_reference(reference)
        for file in _record_files():
            data = json.loads(file.read_text(encoding="utf-8"))
            if data.pop(forget, None) is not None:
                models.write_json(file, data, private=True)
        print(f"'{forget}' удалён из справочника")
        return
    if not reference:
        print("справочник голосов пуст: имена появятся после `bormo name`")
    for person, vectors in sorted(reference.items()):
        print(f"{person}: записей {len(vectors)}")
