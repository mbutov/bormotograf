"""Текст для синтеза речи: всё, что голос прочитал бы неверно, - словами.

Синтезаторы читают только русские слова: Silero латиницу и цифры пропускает,
Piper (espeak) читает числа без согласования ("четыре декабря"), сокращения
по буквам ("тдтп"), а разметку - вслух ("звезда, звезда"). Поэтому перед
синтезом текст приводится к произносимому виду:

* разметка markdown, эмодзи, ссылки и пути к файлам убираются или
  сокращаются до имени;
* сокращения раскрываются: "и т.д." - "и так далее", "руб." - "рублей";
* даты, время, порядковые, проценты и единицы - словами, с согласованием
  по роду и падежу: "4 декабря" - "четвёртое декабря", "до 5 минут" -
  "до пяти минут";
* аббревиатуры читаются по буквам: "ЖКУ" - "жэкэу", "API" - "эй пи ай";
* английские слова - русскими буквами: по словарю частых слов ("Kafka" -
  "кафка") или по правилам чтения.
"""

import html
import re
import sys
import unicodedata

from num2words import num2words


def _sub(pattern, repl, text, flags=0):
    """re.sub, у которого ошибка в замене одного совпадения оставляет его как есть.

    Одна необычная форма (число, дата, единица) не отменяет всю фразу say:
    её прочитает сам синтезатор, причина - в stderr.
    """
    if callable(repl):
        repl = _keep_on_error(repl)
    return re.sub(pattern, repl, text, flags=flags)


def _keep_on_error(repl):
    def safe(m):
        try:
            return repl(m)
        except Exception as e:  # любая ошибка разбора - фрагмент как есть  # noqa: BLE001
            print(f"# озвучка: не разобран фрагмент {m.group(0)!r}: {type(e).__name__}: {e}",
                  file=sys.stderr, flush=True)
            return m.group(0)

    return safe

# --- разметка и символы ----------------------------------------------------

URL = re.compile(r"\b(?:https?://|www\.)[^\s<>\"']+[^\s<>\"'.,;:!?)]", re.I)
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
# путь к файлу: с расширением в конце или с явным началом (/, ~/, ./); без них слова через
# косую черту - перечисление ("Linux/Windows/macOS", "да/нет/не знаю"), его читать целиком
PATH = re.compile(r"(?<![\w/])(?:~|\.{1,2})?/?(?:[\w.-]+/)+([\w-]+\.[A-Za-z]\w{0,4})\b"
                  r"|(?<![\w/])(?:~/|\.{1,2}/|/)(?:[\w.-]+/)+([\w.-]+)")
# символы-знаки, которые читаются словами: не путать с эмодзи
# знаки валют: перед числом ($20) и после (100 ₸); ¥ - юань (и иена), ₽ - российский
# рубль; у белорусского знака в Unicode нет (по 18.0), пишут Br или BYN
CURRENCY_SIGNS = "$€₽£¥₸₴₺₹₾₼₩₿֏\u20c0\u20c3"
KEEP_SYMBOLS = set("№°%©" + CURRENCY_SIGNS)
EMOJI_PARTS = "\ufe0e\ufe0f\u200d\u20e3"  # варианты начертания, склейка, рамка клавиши
MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
CODE_BLOCK = re.compile(r"```.*?```", re.S)
# HTML: <b>, </i>, <a href="...">, <br/> - текст Telegram и писем
# открывающий тег - не сразу после буквы или цифры: "если a<b и c>d" - сравнение, а не тег
HTML_TAG = re.compile(r"(?<!\w)<[A-Za-z][\w-]*(?:\s[^<>]*)?/?>|</[A-Za-z][\w-]*\s*>")


def _strip_markup(text):
    text = _sub(CODE_BLOCK, " ", text)
    text = html.unescape(_sub(HTML_TAG, " ", text))
    text = _sub(MD_LINK, r"\1", text)
    text = _sub(r"(ссылк\w*)\s*:?\s*" + URL.pattern, r"\1", text, flags=re.I)
    text = _sub(URL, "ссылка", text)
    text = _sub(EMAIL, " почта ", text)
    text = _sub(PATH, lambda m: m.group(1) or m.group(2), text)
    text = text.replace("`", "")
    text = _sub(r"(?<!\w)[:;]-?[)(DPp](?!\w)", "", text)      # смайлики
    text = _sub(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b", "", text)  # хеши коммитов
    text = _sub(r"(?<![\w.])\.(?=[A-Za-z]\w*)", "точка ", text)  # .env
    text = _sub(r"(?<=\w)_(?=\w)", " ", text)
    text = _sub(r"(\*\*|__|\*|~~)(?=\S)(.+?)(?<=\S)\1", r"\2", text)
    # Заголовки и пункты списков - отдельные фразы; строки абзаца, разбитого
    # переносами, склеиваются.
    blocks, current = [], []
    for line in text.splitlines():
        marker = re.match(r"^\s{0,3}(?:#{1,6}|>|[-*+•]|\d+[.)])\s+", line)
        if marker or not line.strip():
            if current:
                blocks.append(" ".join(current))
            current = []
        if line.strip():
            current.append(line[marker.end():].strip() if marker else line.strip())
    if current:
        blocks.append(" ".join(current))
    if len(blocks) > 1:
        blocks = [b if re.search(r"[.!?:;,]$", b) else b + "." for b in blocks]
    text = " ".join(blocks)
    # эмодзи и прочие пиктограммы
    text = "".join(ch for ch in text if ch in KEEP_SYMBOLS or
                   (unicodedata.category(ch) not in ("So", "Cs", "Co") and ch not in EMOJI_PARTS
                    and not "\U0001f3fb" <= ch <= "\U0001f3ff"))  # и оттенки кожи
    return text


# --- сокращения ------------------------------------------------------------

ABBREVIATIONS = [
    (r"\bи\s?т\.\s?д\.", "и так далее"),
    (r"\bи\s?т\.\s?п\.", "и тому подобное"),
    (r"\bи\s?др\.", "и другие"),
    (r"\bи\s?пр\.", "и прочее"),
    (r"\bв\s?т\.\s?ч\.", "в том числе"),
    (r"\bт\.\s?е\.", "то есть"),
    (r"\bт\.\s?к\.", "так как"),
    (r"\bт\.\s?н\.", "так называемый"),
    (r"\bт\.\s?о\.", "таким образом"),
    (r"\bт\.\s?д\.", "так далее"),
    (r"(?<!\d)(?<!\d\s)\bсм\.(?=\s+[^\d\s])", "смотри"),  # после числа - сантиметры
    (r"\bнапр\.", "например"),
    (r"\bприм\.", "примечание"),
    (r"\bстр\.(?=\s*\d)", "страница"),
    (r"\bрис\.(?=\s*\d)", "рисунок"),
    (r"\bтабл\.(?=\s*\d)", "таблица"),
    (r"\bтел\.", "телефон"),
    (r"\bдоб\.", "добавочный"),
    (r"\bул\.", "улица"),
    (r"\bпр-т\b", "проспект"),
    (r"\bдр\.", "другие"),
    (r"№\s*", "номер "),
    (r"§\s*", "параграф "),
    (r"\bп\.\s*(?=\d)", "пункт "),
    (r"\bпн\s*[-–—]\s*пт\b", "с понедельника по пятницу"),
    (r"\bпн\s*[-–—]\s*сб\b", "с понедельника по субботу"),
    (r"\bvs\.?(?=\s)", "против"),
    (r"\betc\b\.?", "и так далее"),
    (r"\be\.g\.", "например"),
    (r"\bi\.e\.", "то есть"),
]

# --- числа -----------------------------------------------------------------

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]
MONTH_RE = "|".join(MONTHS)
# месяц в других падежах: в декабре 2026 г., декабрь 2026 - год после него в родительном (#149)
MONTH_FORMS = [f"{stem}{end}" for stem in ("январ", "феврал", "апрел", "июн", "июл", "сентябр", "октябр", "ноябр",
                                           "декабр") for end in ("ь", "е", "ю", "ём", "ем")] + \
              [f"{stem}{end}" for stem in ("март", "август") for end in ("", "е", "у", "ом")] + ["май", "мае", "маю", "маем"]
ANY_MONTH_RE = "|".join(MONTHS + MONTH_FORMS)

# падеж числа по предлогу перед ним
PREPOSITION_CASE = {
    "от": "genitive", "до": "genitive", "из": "genitive", "без": "genitive", "около": "genitive",
    "после": "genitive", "кроме": "genitive", "для": "genitive", "у": "genitive", "с": "genitive",
    "со": "genitive", "свыше": "genitive", "более": "genitive", "менее": "genitive",
    "течение": "genitive", "продолжение": "genitive", "вместо": "genitive", "среди": "genitive",
    # больше 5 минут, старше 18 лет, порядка 5%, нет 1 файла (#147); перед счётом предметов -
    # именительный ("ниже 3 варианта", "нет 3 дня"), см. _case_of
    "больше": "genitive", "меньше": "genitive", "старше": "genitive", "младше": "genitive",
    "дольше": "genitive", "выше": "genitive", "ниже": "genitive", "порядка": "genitive", "нет": "genitive",
    "к": "dative", "ко": "dative", "согласно": "dative",
    "о": "prepositional", "об": "prepositional", "при": "prepositional",
    "через": "accusative", "за": "accusative", "про": "accusative", "спустя": "accusative",
}

# деньги с двумя знаками после запятой: 1500,50 руб. - "рублей пятьдесят копеек" (#148)
SUBUNITS = {**dict.fromkeys(("руб", "р", "₽", "rub", "byn", "br"), "коп"),
            **dict.fromkeys(("$", "usd", "€", "eur"), "цент")}

# существительные после числа: (род, одна, две-четыре, пять и больше, дробь)
UNITS = {
    "руб": ("m", "рубль", "рубля", "рублей", "рубля"),
    "р": ("m", "рубль", "рубля", "рублей", "рубля"),
    "₽": ("m", "российский рубль", "российских рубля", "российских рублей", "российского рубля"),
    "коп": ("f", "копейка", "копейки", "копеек", "копейки"),
    "цент": ("m", "цент", "цента", "центов", "цента"),
    "$": ("m", "доллар", "доллара", "долларов", "доллара"),
    "€": ("m", "евро", "евро", "евро", "евро"),
    "usd": ("m", "доллар", "доллара", "долларов", "доллара"),
    "eur": ("m", "евро", "евро", "евро", "евро"),
    # по коду и знаку страна известна - называем её; "руб.", "р." - просто рубли
    "rub": ("m", "российский рубль", "российских рубля", "российских рублей", "российского рубля"),
    "byn": ("m", "белорусский рубль", "белорусских рубля", "белорусских рублей", "белорусского рубля"),
    "br": ("m", "белорусский рубль", "белорусских рубля", "белорусских рублей", "белорусского рубля"),
    "£": ("m", "фунт", "фунта", "фунтов", "фунта"),
    "gbp": ("m", "фунт", "фунта", "фунтов", "фунта"),
    "¥": ("m", "юань", "юаня", "юаней", "юаня"),
    "cny": ("m", "юань", "юаня", "юаней", "юаня"),
    "rmb": ("m", "юань", "юаня", "юаней", "юаня"),
    "jpy": ("f", "иена", "иены", "иен", "иены"),
    "₸": ("m", "тенге", "тенге", "тенге", "тенге"),
    "kzt": ("m", "тенге", "тенге", "тенге", "тенге"),
    "₴": ("f", "гривна", "гривны", "гривен", "гривны"),
    "uah": ("f", "гривна", "гривны", "гривен", "гривны"),
    "chf": ("m", "франк", "франка", "франков", "франка"),
    "pln": ("m", "злотый", "злотых", "злотых", "злотого"),
    "zł": ("m", "злотый", "злотых", "злотых", "злотого"),
    "₺": ("f", "лира", "лиры", "лир", "лиры"),
    "try": ("f", "лира", "лиры", "лир", "лиры"),
    "₹": ("f", "рупия", "рупии", "рупий", "рупии"),
    "inr": ("f", "рупия", "рупии", "рупий", "рупии"),
    "₾": ("m", "лари", "лари", "лари", "лари"),
    "gel": ("m", "лари", "лари", "лари", "лари"),
    "֏": ("m", "драм", "драма", "драмов", "драма"),
    "amd": ("m", "драм", "драма", "драмов", "драма"),
    "₼": ("m", "манат", "маната", "манатов", "маната"),
    "azn": ("m", "манат", "маната", "манатов", "маната"),
    "uzs": ("m", "сум", "сума", "сумов", "сума"),
    "kgs": ("m", "сом", "сома", "сомов", "сома"),
    "\u20c0": ("m", "сом", "сома", "сомов", "сома"),
    "₩": ("f", "вона", "воны", "вон", "воны"),
    "krw": ("f", "вона", "воны", "вон", "воны"),
    "aed": ("m", "дирхам", "дирхама", "дирхамов", "дирхама"),
    "\u20c3": ("m", "дирхам", "дирхама", "дирхамов", "дирхама"),
    "cad": ("m", "канадский доллар", "канадских доллара", "канадских долларов", "канадского доллара"),
    "aud": ("m", "австралийский доллар", "австралийских доллара", "австралийских долларов",
            "австралийского доллара"),
    "₿": ("m", "биткоин", "биткоина", "биткоинов", "биткоина"),
    "btc": ("m", "биткоин", "биткоина", "биткоинов", "биткоина"),
    "%": ("m", "процент", "процента", "процентов", "процента"),
    "тыс": ("f", "тысяча", "тысячи", "тысяч", "тысячи"),
    "млн": ("m", "миллион", "миллиона", "миллионов", "миллиона"),
    "млрд": ("m", "миллиард", "миллиарда", "миллиардов", "миллиарда"),
    "шт": ("f", "штука", "штуки", "штук", "штуки"),
    "кг": ("m", "килограмм", "килограмма", "килограммов", "килограмма"),
    "kg": ("m", "килограмм", "килограмма", "килограммов", "килограмма"),
    "л": ("m", "литр", "литра", "литров", "литра"),
    "мл": ("m", "миллилитр", "миллилитра", "миллилитров", "миллилитра"),
    "г": ("m", "грамм", "грамма", "граммов", "грамма"),
    "км/ч": ("m", "километр в час", "километра в час", "километров в час", "километра в час"),
    "м/с": ("m", "метр в секунду", "метра в секунду", "метров в секунду", "метра в секунду"),
    "км": ("m", "километр", "километра", "километров", "километра"),
    "km": ("m", "километр", "километра", "километров", "километра"),
    "м": ("m", "метр", "метра", "метров", "метра"),
    "см": ("m", "сантиметр", "сантиметра", "сантиметров", "сантиметра"),
    "мм": ("m", "миллиметр", "миллиметра", "миллиметров", "миллиметра"),
    "ч": ("m", "час", "часа", "часов", "часа"),
    "мин": ("f", "минута", "минуты", "минут", "минуты"),
    "сек": ("f", "секунда", "секунды", "секунд", "секунды"),
    "мс": ("f", "миллисекунда", "миллисекунды", "миллисекунд", "миллисекунды"),
    "кб": ("m", "килобайт", "килобайта", "килобайт", "килобайта"),
    "мб": ("m", "мегабайт", "мегабайта", "мегабайт", "мегабайта"),
    "гб": ("m", "гигабайт", "гигабайта", "гигабайт", "гигабайта"),
    "тб": ("m", "терабайт", "терабайта", "терабайт", "терабайта"),
    "гц": ("m", "герц", "герца", "герц", "герца"),
    "кгц": ("m", "килогерц", "килогерца", "килогерц", "килогерца"),
    "мгц": ("m", "мегагерц", "мегагерца", "мегагерц", "мегагерца"),
    "ггц": ("m", "гигагерц", "гигагерца", "гигагерц", "гигагерца"),
    "°c": ("m", "градус Цельсия", "градуса Цельсия", "градусов Цельсия", "градуса Цельсия"),
    "°": ("m", "градус", "градуса", "градусов", "градуса"),
}
UNIT_RE = "|".join(re.escape(u) for u in sorted(UNITS, key=len, reverse=True))

# существительные женского рода, с которыми число согласуется ("две минуты")
UNIT_AFTER = re.compile(rf"\s*({UNIT_RE})(?:\.|(?![\w/]))", re.I)


def _unit_phrase(value, key, case):
    """Целое число с единицей: "десять минут", "через одну минуту", "до двадцати одного рубля"."""
    gender, one, few, many, frac = UNITS[key]
    single = value % 10 == 1 and value % 100 != 11
    if case == "accusative":  # "через одну минуту": у женского рода в единственном числе своя форма
        one = _sub(r"я$", "ю", _sub(r"а$", "у", one)) if gender == "f" else one
        return f"{cardinal(value, case, gender)} {plural(value, one, few, many)}"
    if case == "genitive":  # frac - родительный единственного: "до двадцати одного рубля"
        return f"{cardinal(value, case, gender)} {frac if single else many}"
    if case in ("dative", "prepositional"):  # "к пяти процентам", "при одной минуте"
        return f"{cardinal(value, case, gender)} {_unit_form(one, case, not single)}"
    if case != "nominative":
        return f"{cardinal(value, case, gender)} {few}"
    return f"{cardinal(value, gender=gender)} {plural(value, one, few, many)}"


def _unit_form(one, case, many):
    """Единица в дательном или предложном падеже - из именительного единственного.

    "процент" - "процентам", "минута" - "минутах", "российский рубль" - "российским рублям";
    несклоняемые ("евро", "тенге") и хвост ("в час", "Цельсия") не меняются.
    """
    dative = case == "dative"

    def adjective(word):  # российский, злотый
        if many:
            return word[:-2] + ("и" if word.endswith("ий") else "ы") + ("м" if dative else "х")
        return word[:-2] + ("ому" if dative else "ом")

    def noun(word):
        if re.search(r"[оеиу]$", word):
            return word
        if re.search(r"(ый|ий)$", word):
            return adjective(word)
        if word.endswith("ия"):  # рупия
            return word[:-1] + (("ям" if dative else "ях") if many else "и")
        if word.endswith(("ь", "я")):  # рубль, юань
            return word[:-1] + (("ям" if dative else "ях") if many else ("ю" if dative and word.endswith("ь") else "е"))
        if word.endswith("а"):  # минута, тысяча
            return word[:-1] + (("ам" if dative else "ах") if many else "е")
        return word + (("ам" if dative else "ах") if many else ("у" if dative else "е"))  # процент, час

    words = one.split()
    head = 1 if len(words) > 1 and re.search(r"(ий|ый)$", words[0]) else 0
    return " ".join([*map(adjective, words[:head]), noun(words[head]), *words[head + 1:]])


# средний род после 1: одно место, одно изменение; "раз", "разработчик", "день", "местный" - мужской (#146)
NEUTER = re.compile(r"(?:мест[оаеу]|окн[оаеу]|сообщени\w*|задани\w*|событи\w*|\w{2,}ие|\w+ств[оаеу])\b",
                    re.I)  # не "-ия": линия

FEMININE = re.compile(r"(минут|секунд|недел|задач|ошиб|строк|верси|страниц|копе|штук|тысяч|"
                      r"встреч|запис|причин|проблем|команд|итераци|час(ть|ти|тей)|"
                      r"книг|машин|компани|систем|функци|таблиц|колонк|услуг|позици|"
                      r"заявк|сборк|ветк|правк|попытк|минуточк|точк|копи|групп|роли|рол[ьей])",
                      re.I)


def _sentence_end(text, end, matched):
    """Точка сокращения в конце предложения - ещё и конец предложения: её сохранить."""
    if matched.endswith(".") and re.match(r"\s*$|\s+[A-ZА-ЯЁ]", text[end:]):
        return "."
    return ""


def plural(n, one, few, many):
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


DIGIT_NAMES = ["ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
# у чисел от 34 цифр (длинные номера, идентификаторы) num2words не знает названий разрядов,
# а длинную дробь не может разобрать (ValueError)
TOO_LONG = (KeyError, IndexError, OverflowError, ValueError)


def _by_digits(value):
    """Число по цифрам: "один ноль ноль"."""
    text = str(value) if isinstance(value, int) or abs(value) < 1e15 else f"{value:.0f}"
    names = {"-": "минус", ".": "точка"}
    return " ".join(DIGIT_NAMES[int(ch)] if ch.isdigit() else names[ch] for ch in text if ch.isdigit() or ch in names)


def cardinal(value, case="nominative", gender="m"):
    # винительный при счёте предметов совпадает с именительным, кроме "одну"
    if case == "accusative" and not (gender == "f" and value % 10 == 1 and value % 100 != 11):
        case = "nominative"
    try:
        try:
            words = num2words(value, lang="ru", case=case, gender=gender)
        except (TypeError, NotImplementedError):
            words = num2words(value, lang="ru")
    except TOO_LONG:
        return _by_digits(value)
    # "одна тысяча пятьсот" так не говорят: "тысяча пятьсот"
    return _sub(r"^(?:одн\w*|один) (тысяч\w*|миллион\w*|миллиард\w*)", r"\1", words)


def fraction(value, gender="m", case="nominative"):
    """1.5 - полтора, 2.5 - два с половиной, иначе - целые и доли."""
    whole = int(value)
    if value - whole == 0.5:
        if whole == 1:
            if case not in ("nominative", "accusative"):
                return "полутора"
            return "полторы" if gender == "f" else "полтора"
        if whole > 1:
            return f"{cardinal(whole, case, gender)} с половиной"
    return cardinal(value)


def ordinal(value, case="nominative", gender="m"):
    try:
        try:
            return num2words(value, lang="ru", to="ordinal", case=case, gender=gender)
        except (TypeError, NotImplementedError):
            return num2words(value, lang="ru", to="ordinal")
    except TOO_LONG:
        return _by_digits(value)


# перед номером через точку: Python 3.12, версия 2.1, сборка 2.0, раздел 3.2 - "три точка два"
DOTTED_BEFORE = re.compile(r"(\b[A-Za-z][\w+#-]*|\b(?:верси\w*|раздел\w*|пункт\w*|глав[аеуы]|шаг\w*|"
                           r"параграф\w*|релиз\w*|сборк\w*|выпуск\w*|обновлени\w*|патч\w*|билд\w*|"
                           r"апдейт\w*|ветк\w*|спринт\w*|этап\w*))\s*$", re.I)
# 2.0, 5.0 - номер: "две целых ноль десятых" так не говорят
DOTTED_ZERO = re.compile(r"\d+\.0")


def _dotted(raw):
    return " точка ".join(cardinal(int(x)) for x in raw.split("."))


# не существительные: после них число не меняет падеж и род
NOT_NOUN = {
    "и", "или", "а", "но", "из", "по", "на", "в", "во", "с", "со", "до", "от", "за", "к", "раз", "раза", "года",
    "лет", "год", "нет", "да", "это", "уже", "ещё", "еще", "так", "как", "где", "что", "чем", "для", "без", "при",
    "про", "над", "под", "через", "после", "она", "они", "оно", "мы", "вы", "меня", "тебя", "себя", "когда",
    "тогда", "всегда", "никогда", "сюда", "туда", "куда", "была", "были", "эти", "почти", "там", "тут", "сам",
    "сами", "вам", "нам", "вами", "нами", "ими", "им", "ним", "них", "всем", "ей", "ней", "всей", "своей", "моей",
    "нашей", "вашей", "этой", "сразу", "пофигу", "внизу", "наверху", "почему", "сверху", "снизу", "готов",
    "ах", "ох", "ух", "ну", "чтобы", "тоже", "можно", "нужно", "надо", "очень", "просто", "вообще",
}


# мужского рода на -а/-я: "один мужчина"
MASCULINE_A = {"мужчина", "мужчину", "мужчины", "папа", "папу", "дядя", "дядю", "юноша", "юношу", "дедушка",
               "дедушку", "судья", "судью", "мужика", "человека", "дня", "часа", "раза", "года", "месяца"}


def _case_after(value, nxt):
    """Падеж числа по окончанию существительного после него: "2 часов" - двух.

    Именительный и винительный при счёте требуют "2 часа", "5 часов", "1 час";
    другая форма существительного выдаёт падеж. Прилагательные ("рабочих")
    пропускаются. Для 5 и больше родительный не отличить от счёта, там
    решают только окончания дательного, творительного и предложного.
    """
    words = re.findall(r"[а-яё]+", nxt[:60].lower())
    while words and len(words) > 1 and re.search(r"(ых|их)$", words[0]):
        words.pop(0)  # прилагательное во множественном
    if not words or words[0] in NOT_NOUN or len(words[0]) < 3 or not re.match(r"\s*[а-яё]", nxt.lower()):
        return None
    noun = words[0]
    if re.search(r"(ому|ему)$", noun):
        return None  # "тому", "этому" - не существительное
    if re.search(r"(ами|ями|ьми)$", noun):  # "детьми", "людьми" - тоже творительный
        return "instrumental"
    if re.search(r"(?<!м)(ам|ям)$", noun):  # "программ" - родительный
        return "dative"
    if re.search(r"(ах|ях)$", noun):
        return "prepositional"
    last, tens = value % 10, value % 100
    feminine = bool(FEMININE.match(noun))
    if 2 <= last <= 4 and not 12 <= tens <= 14:
        # родительный множественного: "часов", "дней", "версий"; без окончания - только
        # у известных слов женского рода ("минут", "задач"): "будет", "через" - не существительные
        if re.search(r"(ов|ев|ёв|ей|ий)$", noun) or (FEMININE.match(noun) and re.search(r"[бвгджзклмнпрстфхцчшщь]$", noun)):
            return "genitive"
        return None
    if last == 1 and tens != 11 and feminine:  # род известен только у слов из списка
        if re.search(r"[ую]$", noun):
            return "accusative"
        if re.search(r"[ыи]$", noun):
            return "genitive"
    return None


def _case_before(text, pos):
    if re.search(r"\bиз-(?:за|под)\s*$", text[:pos], re.I):  # из-за 2 ошибок, а не "за" (#147)
        return "genitive"
    m = re.search(r"(\w+)\s*$", text[:pos])
    return PREPOSITION_CASE.get(m.group(1).lower(), "nominative") if m else "nominative"


COUNT_OR_GENITIVE = {"больше", "меньше", "старше", "младше", "дольше", "выше", "ниже", "порядка", "нет"}
# "выше", "ниже" - ещё и "в тексте выше": родительный только с мерой ("ниже 5 градусов"),
# а "ниже 5 примеров" - счёт
POSITION = {"выше", "ниже"}
MEASURE = re.compile(r"(градус|процент|балл|метр|километр|сантиметр|миллиметр|грамм|килограмм|тонн|литр|"
                     r"рубл|доллар|евро|копе|цент|минут|секунд|час|дн|дня|дней|недел|месяц|лет|год|раз|"
                     r"тысяч|миллион|миллиард|уровн|этаж|отметк|нол|нул)", re.I)


def _case_of(text, pos, value, nxt=None):
    """Падеж числа value в text[pos:]: по слову перед ним (#147).

    nxt - текст после числа, если за ним не единица: после "больше", "нет" и т.п. существительное
    в форме счёта ("ниже 3 варианта", "нет 3 дня") оставляет именительный; "по 1 рублю" - дательный,
    только если и существительное в дательном.
    """
    case = _case_before(text, pos)
    before = text[:pos]
    word = (re.findall(r"(\w+)\s*$", before) or [""])[0].lower()
    if case == "genitive" and word in COUNT_OR_GENITIVE and nxt is not None and isinstance(value, int):
        noun = (re.findall(r"^\s*([а-яё]+)", nxt.lower()) or [""])[0]
        last, tens = value % 10, value % 100
        if noun and word in POSITION and not MEASURE.match(noun):
            return "nominative"
        if noun and 1 <= last <= 4 and not 11 <= tens <= 14:
            if last == 1:
                counted = not re.search(r"[аяыи]$", noun) or (FEMININE.match(noun) and noun.endswith(("а", "я")))
            else:
                counted = _case_after(value, nxt) != "genitive"
            if counted:
                return "nominative"
    if case == "nominative" and isinstance(value, int) and value % 10 == 1 and value % 100 != 11 \
            and re.search(r"\bпо\s*$", before, re.I) and not re.search(r"\bс\s+\d+\s+по\s*$", before, re.I):
        noun = (re.findall(r"^\s*([а-яё]+)", nxt.lower()) or [""])[0] if nxt is not None else ""
        if nxt is None or re.search(r"(у|ю|е)$", noun):  # по 1 рублю, по 1 таблетке; "по 21." - нет
            return "dative"
    return case


# Дата в именительном ("сегодня четвёртое декабря") только после этих слов, в
# начале фразы и после двоеточия или тире; в связном тексте - родительный
# ("встреча четвёртого декабря").
NOMINATIVE_DATE = re.compile(r"(?:^|[.!?:\n]|\s[-–—]|\b(?:сегодня|завтра|вчера|послезавтра|позавчера|"
                             r"это|был|было|будет|наступило|наступит|дата))\s*$", re.I)


def _date_case(text, pos):
    case = _case_before(text, pos)
    if case != "nominative":
        return case
    if re.search(r"\b(по|на|за)\s*$", text[:pos]):
        return "accusative"
    return "nominative" if NOMINATIVE_DATE.search(text[:pos]) else "genitive"


def _date(day, month, year, case):
    words = f"{ordinal(day, case, 'n')} {MONTHS[month - 1]}"
    if year:
        words += f" {ordinal(year, 'genitive')} года"
    return words


# +7 (495) 123-45-67, +375 29 123-45-67, 8 916 123 45 67; городской 123-45-67 - только через дефисы
PHONE = re.compile(r"(?<![\w+])(?:(\+?\d{1,3})[\s(-]*)?\(?\d{2,3}\)?[\s-]*\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)"
                   r"|(?<![\w+-])\d{3}-\d{2}-\d{2}(?![\d-])")
CARD = re.compile(r"(?<![\w-])(\d{4})([ -])(\d{4})\2(\d{4})\2(\d{4})(?![\d-])")  # номер карты группами по четыре


def _digit_words(digits):
    return " ".join(DIGIT_NAMES[int(d)] for d in digits)


def _phone(m):
    plus = m.group(0).lstrip().startswith("+")
    groups = re.findall(r"\d+", m.group(0))
    if len(groups) == 1:
        number = groups[0]
        # слитный номер: +79161234567, 89161234567, +375291234567 - страна, оператор, 3-2-2
        if len(number) in (11, 12) and (plus or number[0] in "78"):
            head, tail = number[:-7], number[-7:]
            groups = [head[:-3 if len(head) == 4 else -2], head[-3 if len(head) == 4 else -2:],
                      tail[:3], tail[3:5], tail[5:]]
        else:
            return m.group(0)  # просто число: его прочитают правила ниже
    words = [cardinal(int(g)) if not g.startswith("0") else _digit_words(g) for g in groups]
    return ("плюс " if plus else "") + ", ".join(words)


COMMON_FRACTIONS = {("1", "2"): "одна вторая", ("1", "3"): "одна третья", ("2", "3"): "две третьих",
                    ("1", "4"): "одна четвёртая", ("3", "4"): "три четвёртых"}
# после "на 1" - не существительное в предложном падеже ("на одном файле"), а сравнение
COMPARATIVES = set("больше меньше более менее выше ниже дальше ближе раньше позже лучше хуже чаще реже дороже "
                   "дешевле быстрее медленнее старше младше длиннее короче".split())


def _accusative_fraction(words, before):
    """Дробь после "на", "в", "за", "через": "на одну целую пять сотых"."""
    if re.search(r"\b(на|в|за|через|про)\s*$", before, re.I):
        return _sub(r"\bодна целая\b", "одну целую", words)
    return words


# "/" после единицы или суммы - "в", "за": 100 руб./шт., $20/мес, 10 Мбит/с, 5 km/h (#207)
PER_UNIT = {"мес": "в месяц", "месяц": "в месяц", "год": "в год", "г": "в год", "нед": "в неделю",
            "неделю": "в неделю", "день": "в день", "дн": "в день", "сут": "в сутки", "ч": "в час", "час": "в час",
            "h": "в час", "мин": "в минуту", "min": "в минуту", "с": "в секунду", "сек": "в секунду",
            "s": "в секунду", "шт": "за штуку", "кг": "за килограмм", "kg": "за килограмм", "л": "за литр",
            "м": "за метр", "чел": "на человека"}
PER_RE = "|".join(re.escape(u) for u in sorted(PER_UNIT, key=len, reverse=True))


def _per_units(text):
    """100 руб./шт. - "за штуку", $20/мес - "в месяц": косая после единицы или суммы - не "или"."""
    return _sub(rf"(?<=[\w.%{re.escape(CURRENCY_SIGNS)}])(?<!\s)/({PER_RE})(\.?)(?![\w/])",
                lambda m: f" {PER_UNIT[m.group(1).lower()]}{_sentence_end(m.string, m.end(), m.group(0))}",
                text, flags=re.I)


def _dotted_thousands(text):
    """1.000.000 - разряды через точку: число, а не версия; 192.168.100.200 - адрес, не трогать (#207)."""
    def number(m):
        groups = m.group(0).split(".")
        address = len(groups) == 4 and all(int(g) <= 255 and (g == "0" or not g.startswith("0")) for g in groups)
        return m.group(0) if address else "".join(groups)

    return _sub(r"(?<![\w.])\d{1,3}(?:\.\d{3}){2,}(?![\w.]?\d)", number, text)


def _percent_adjectives(text):
    """5%-ный - как "5-процентный": пятипроцентный (#207)."""
    return _sub(r"(\d)\s?%-(?=[а-яё])", r"\1-процент", text)


def _codes_and_signs(text):
    """Номера карт и телефоны, плюс и равно между числами."""
    text = _sub(CARD, lambda m: ", ".join(_digit_words(m.group(i)) for i in (1, 3, 4, 5)), text)
    text = _sub(PHONE, _phone, text)
    # +5%, 2+2=4: знаки между числами - словами (плюс перед телефоном уже прочитан)
    text = _sub(r"(?<![\w\d])\+(?=\d)", "плюс ", text)
    text = _sub(r"(?<=\d)\s?\+\s?(?=\d)", " плюс ", text)
    text = _sub(r"(?<=\d)\s?=\s?(?=\d)", " равно ", text)
    return text


def _scaled_units(text):
    """Единица после разряда: 10 тыс. км, 5 млн руб."""
    # 10 тыс. км, 5 млн руб, 100 тыс. $: единица после разряда - во множественном (#148); только сразу
    # после цифр с разрядом: "Тысяча г. Москвы", "тысячам пользователей" - не трогать
    text = _sub(rf"(?<=\d)(\s*(?:тыс|млн|млрд)\.?)\s*({UNIT_RE})(\.|(?![\w/]))",
                lambda m: f"{m.group(1)} {UNITS[m.group(2).lower().rstrip('.')][3]}"
                          f"{_sentence_end(m.string, m.end(), m.group(0))}", text, flags=re.I)
    return text


def _durations(text):
    """Длительность 1:30:00."""
    # 1:30:00 - длительность
    def duration(m):
        h, mi, sec = int(m.group(1)), int(m.group(2)), int(m.group(3))
        parts = [f"{cardinal(h)} {plural(h, 'час', 'часа', 'часов')}"] if h else []
        if mi:
            parts.append(f"{cardinal(mi, gender='f')} {plural(mi, 'минута', 'минуты', 'минут')}")
        if sec:
            parts.append(f"{cardinal(sec, gender='f')} {plural(sec, 'секунда', 'секунды', 'секунд')}")
        return " ".join(parts) or "ноль секунд"

    text = _sub(r"\b(\d{1,2}):(\d{2}):(\d{2})\b", duration, text)
    return text


def _iso_dates(text):
    """Дата 2026-12-31."""
    # 2026-12-31
    text = _sub(r"\b(\d{4})-(\d{2})-(\d{2})\b",
                  lambda m: _date(int(m.group(3)), int(m.group(2)), int(m.group(1)), _date_case(text, m.start()))
                  if 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31 else m.group(0), text)
    return text


def _dot_times(text):
    """Время через точку: с 9.00 до 18.00."""
    # с 9.00 до 18.00: время, если минуты не могут быть месяцем
    text = _sub(r"\b(с|до|в|к|от|после|около|по)(\s+)(\d{1,2})\.(\d{2})\b(?!\.\d)",
                  lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}:{m.group(4)}"
                  if int(m.group(3)) <= 24 and (m.group(4) == "00" or 12 < int(m.group(4)) < 60 and
                                                int(m.group(4)) % 5 == 0)  # 9.30, 18.45; 3.13 - версия или дробь
                  and not re.match(r"\s*(?:раз|%)", m.string[m.end():]) and not UNIT_AFTER.match(m.string[m.end():])
                  else m.group(0),
                  text, flags=re.I)
    return text


def _short_cases(text):
    """Падеж по окончанию: 2-х, 5-ти, 7-мя."""
    # 2-х, 5-ти, 7-ми - родительный (предложный), 7-мя, 5-тью - творительный
    def short_case(m):
        value, end = int(m.group(1)), m.group(2)
        if end == "х" and not (2 <= value % 10 <= 4 and value < 100 and not 12 <= value % 100 <= 14):
            return m.group(0)  # 90-х - порядковое, ниже
        case = "instrumental" if end in ("мя", "тью", "ью", "мью") else "genitive"
        return cardinal(value, case, "f" if FEMININE.match(text[m.end():].lstrip()) else "m")

    text = _sub(r"\b(\d+)-(х|ти|ми|и|мя|тью|ью|мью)\b", short_case, text)
    return text


def _dotted_dates(text):
    """Даты 04.12.2026, 04.12."""
    # даты: 04.12.2026, 04.12
    def date(m):
        if not m.group(3) and DOTTED_BEFORE.search(text[:m.start()]):
            return _dotted(f"{m.group(1)}.{m.group(2)}") + (m.group(4) or "")  # Python 3.12 - не дата
        if not m.group(3) and not m.group(4) and (
                UNIT_AFTER.match(text[m.end():]) or re.search(rf"[{re.escape(CURRENCY_SIGNS)}]\s?$", text[:m.start()])):
            return m.group(0)  # 5.10 руб., $5.10, 1.05% - число с единицей, а не пятое октября
        day, month = int(m.group(1)), int(m.group(2))
        if not (1 <= day <= 31 and 1 <= month <= 12):
            return m.group(0)
        year = m.group(3)
        year = int(year) + (2000 if year and len(year) == 2 else 0) if year else None
        tail = " " if m.group(4) else ""
        return _date(day, month, year, _date_case(text, m.start())) + tail

    text = _sub(r"\b(\d{1,2})\.(\d{2})(?:\.(\d{4}|\d{2}))?(?!\.?\d)(\s*г\.)?", date, text)
    return text


def _days_of_month(text):
    """День месяца и диапазоны дней: 4 декабря, 4-10 декабря, с 1 по 5 декабря."""
    # 4-10 декабря: "с четвёртого по десятое декабря"
    def day_range(m):
        a, b = int(m.group(1)), int(m.group(2))
        case = _case_before(text, m.start())
        if case != "nominative":  # до 3-4 декабря: "до третьего - четвёртого декабря"
            return f"{ordinal(a, case, 'n')} - {ordinal(b, case, 'n')} {m.group(3)}"
        return f"с {ordinal(a, 'genitive', 'n')} по {ordinal(b, 'accusative', 'n')} {m.group(3)}"

    # с 1 по 5 декабря: "с первого по пятое декабря"
    text = _sub(rf"\b(со?)\s+(\d{{1,2}})\s+по\s+(\d{{1,2}})\s+({MONTH_RE})",
                  lambda m: f"{m.group(1)} {ordinal(int(m.group(2)), 'genitive', 'n')} по "
                            f"{ordinal(int(m.group(3)), 'accusative', 'n')} {m.group(4)}", text, flags=re.I)
    text = _sub(rf"\b(\d{{1,2}})\s*[-–—]\s*(\d{{1,2}})\s+({MONTH_RE})", day_range, text)

    # 4 декабря: "четвёртое декабря", "до четвёртого декабря"
    def day_month(m):
        return f"{ordinal(int(m.group(1)), _date_case(text, m.start()), 'n')} {m.group(2)}"

    text = _sub(rf"\b(\d{{1,2}})\s+({MONTH_RE})\b", day_month, text)
    # 1 мая 2026 прошла: год после месяца - и без слова "года"
    text = _sub(rf"\b({MONTH_RE})\s+(\d{{4}})\b(?!\s*(?:г\.|год))",
                  lambda m: f"{m.group(1)} {ordinal(int(m.group(2)), 'genitive')} года", text, flags=re.I)
    return text


def _month_years(text):
    """Год после месяца: в марте 2026."""
    def month_year(m):  # в марте 2026, декабрь 2026 (#149); "в марте 1500 заявок" - не год
        value, nxt = int(m.group(2)), m.string[m.end():]
        noun = (re.findall(r"^\s*([а-яё]+)", nxt.lower()) or [""])[0]
        counted = re.search(r"(ов|ев|ей|ий|ок|ек|ых|их)$", noun) or re.match(rf"\s*({UNIT_RE})(?:\.|(?![\w/]))", nxt, re.I)
        if not 1900 <= value <= 2100 or counted:
            return m.group(0)
        return f"{m.group(1)} {ordinal(value, 'genitive')} года"

    text = _sub(rf"\b({'|'.join(MONTH_FORMS)})\s+(\d{{4}})\b(?![-\w])(?!\s*(?:г\.|год))", month_year, text,
                flags=re.I)
    return text


# год перед числом и форма слова "год" по падежу: "к 2020 г." - "к ... году", "о 2020-2022 гг." - "о ... годах"
YEAR_NOUN = {"nominative": "год", "genitive": "года", "dative": "году", "accusative": "год",
             "instrumental": "годом", "prepositional": "годе"}
YEARS_NOUN = {"nominative": "годы", "genitive": "годов", "dative": "годам", "accusative": "годы",
              "instrumental": "годами", "prepositional": "годах"}
YEARS_CASE = {noun: case for case, noun in YEARS_NOUN.items() if case != "accusative"}
# творительный только для годов: в PREPOSITION_CASE его нет, единицы ("между 5 руб.") его пока не склоняют
YEAR_INSTRUMENTAL = re.compile(r"\b(?:между|над|перед)\s*$", re.I)


def _year_case(text, pos):
    """Падеж года по предлогу перед ним: "в" - предложный, остальное - по PREPOSITION_CASE."""
    before = text[:pos]
    if re.search(r"\bв[оo]?\s*$", before, re.I):
        return "prepositional"
    if YEAR_INSTRUMENTAL.search(before):
        return "instrumental"
    return _case_before(text, pos)


def _year_ordinal(value, case):
    # год неодушевлённый: винительный порядкового - как именительный ("за 2020 год")
    return ordinal(value, "nominative" if case == "accusative" else case)


def _years(text):
    """Годы и их диапазоны: 2026 год, в 2026 г., 2020-2022 гг."""
    # в 2020-2022 гг.: "в две тысячи двадцатом - две тысячи двадцать втором годах"; падеж - по слову
    # "годам", "годами" и т.п., а у "гг." - по предлогу: "к 2020-2022 гг." - "к ... годам"
    def years(m):
        a, b, noun = int(m.group(1)), int(m.group(2)), m.group(3)
        case = _year_case(text, m.start())
        if noun != "гг." and not (noun == "годы" and case == "accusative"):
            case = YEARS_CASE[noun]
        return (f"{_year_ordinal(a, case)} - {_year_ordinal(b, case)} {YEARS_NOUN[case]}"
                f"{_sentence_end(text, m.end(), m.group(0))}")

    text = _sub(r"\b(\d{4})\s*[-–—]\s*(\d{4})\s*(гг\.|годами|годам|годах|годов|годы)(?!\w)", years, text)
    # с 2020 по 2022 год: "с две тысячи двадцатого по две тысячи двадцать второй год" (#149)
    text = _sub(r"\b(со?)\s+(\d{4})\s+по\s+(\d{4})\s*(?:гг\.|г\.|годы|года|год)(?!\w)",
                lambda m: f"{m.group(1)} {ordinal(int(m.group(2)), 'genitive')} по "
                          f"{ordinal(int(m.group(3)))} год{_sentence_end(m.string, m.end(), m.group(0))}", text,
                flags=re.I)
    # от 2020 до 2022 гг.: "от две тысячи двадцатого до две тысячи двадцать второго года"
    text = _sub(r"\b(от|со?)\s+(\d{4})\s+до\s+(\d{4})\s*(?:гг\.|г\.|годов|года)(?!\w)",
                lambda m: f"{m.group(1)} {ordinal(int(m.group(2)), 'genitive')} до "
                          f"{ordinal(int(m.group(3)), 'genitive')} года{_sentence_end(m.string, m.end(), m.group(0))}",
                text, flags=re.I)
    # между 2020 и 2022 гг.: "между две тысячи двадцатым и две тысячи двадцать вторым годами"
    text = _sub(r"\b(между)\s+(\d{4})\s+и\s+(\d{4})\s*(?:гг\.|годами)(?!\w)",
                lambda m: f"{m.group(1)} {ordinal(int(m.group(2)), 'instrumental')} и "
                          f"{ordinal(int(m.group(3)), 'instrumental')} годами"
                          f"{_sentence_end(m.string, m.end(), m.group(0))}", text, flags=re.I)

    # годы: 2026 год, в 2026 году, 2026 г.
    def year(m):
        value, noun = int(m.group(1)), m.group(2)
        case = _year_case(text, m.start())
        if noun.startswith("г."):
            if not 1000 <= value <= 2199:
                return m.group(0)  # 500 г. сыра - граммы
            if re.search(rf"\b({ANY_MONTH_RE})\s*$", text[:m.start()]):
                case = "genitive"  # 5 мая 2026 г.
            # в 2026 г. - "в ... году", о 2026 г. - "о ... годе"
            noun = "году" if case == "prepositional" and re.search(r"\bв[оo]?\s*$", text[:m.start()], re.I) \
                else YEAR_NOUN[case]
        else:
            case = {"год": "nominative", "года": "genitive", "году": "prepositional", "годе": "prepositional",
                    "годом": "instrumental"}.get(noun, "nominative")
            if noun == "году" and re.search(r"\bко?\s*$", text[:m.start()], re.I):
                case = "dative"
        return f"{_year_ordinal(value, case)} {noun}"

    text = _sub(r"\b(\d{3,4})\s*(году|годом|годе|года|год|г\.)(?!\w)", year, text)
    return text


def _clock(text):
    """Время 10:30."""
    # время 10:30
    def clock(m):
        h, mi = int(m.group(1)), int(m.group(2))
        if h > 24 or mi > 59:
            return m.group(0)
        case = _case_before(text, m.start())
        if mi == 0:
            if case == "genitive":
                return f"{cardinal(h, case)} {plural(h, 'часа', 'часов', 'часов')}"
            if case == "dative":
                return f"{cardinal(h, case)} {plural(h, 'часу', 'часам', 'часам')}"
            return f"{cardinal(h)} {plural(h, 'час', 'часа', 'часов')}"
        if case in ("genitive", "dative"):
            return f"{cardinal(h, case)} {cardinal(mi, case, 'f')}"
        return f"{cardinal(h)} {'ноль ' if mi < 10 else ''}{cardinal(mi, gender='f')}"

    text = _sub(r"\b(\d{1,2}):(\d{2})\b", clock, text)
    return text


def _versions(text):
    """Версии 0.3.0, v1.2."""
    # версии 0.3.0, v1.2
    text = _sub(r"\bv?(\d+(?:\.\d+){2,})\b",
                  lambda m: " точка ".join(cardinal(int(x)) for x in m.group(1).split(".")), text)
    return text


def _ordinal_suffixes(text):
    """Порядковые с окончанием: 1-й, 2-я, 5-го."""
    # порядковые с окончанием: 1-й, 2-я, 3-е, 5-го, 10-м
    endings = {"й": ("nominative", "m"), "ый": ("nominative", "m"), "ой": ("genitive", "f"),
               "я": ("nominative", "f"), "ая": ("nominative", "f"), "е": ("nominative", "n"),
               "ое": ("nominative", "n"), "го": ("genitive", "m"), "ого": ("genitive", "m"),
               "му": ("dative", "m"), "ому": ("dative", "m"), "м": ("prepositional", "m"),
               "ом": ("prepositional", "m"), "ю": ("accusative", "f"), "ую": ("accusative", "f"),
               "х": ("prepositional", "m"), "ых": ("prepositional", "m"), "ые": ("nominative", "m")}

    def ordinal_suffix(m):
        case, gender = endings[m.group(2)]
        if m.group(2) in ("е", "ые") and re.match(r"\s*год", text[m.end():]):
            return _sub(r"(ый|ий|ой)$", "ые", ordinal(int(m.group(1))))
        if m.group(2) in ("х", "ых"):
            word = ordinal(int(m.group(1)), "nominative", "m")
            return _sub(r"(ый|ий|ой)$", "ых", word)
        return ordinal(int(m.group(1)), case, gender)

    text = _sub(r"\b(\d+)-(ого|ому|ый|ой|ая|ое|ую|ых|ые|го|му|й|я|е|м|ом|ю|х)\b", ordinal_suffix, text)
    return text


def _compounds(text):
    """Слитные слова с числом: 15-секундный, 3-дневный."""
    # 15-секундный, 3-дневный: число в родительном, слитно
    def compound(m):
        value = int(m.group(1))
        # части - в родительном, но "одно", "сто", "тысяче": двадцатиоднолетний, стопятидесятилетие
        parts = {"одного": "одно", "ста": "сто", "тысячи": "тысяче", "девяноста": "девяносто"}
        head = "".join(parts.get(w, w) for w in cardinal(value, "genitive").split())
        return head + m.group(2)

    text = _sub(r"\b(\d+)-([а-яё]{4,}(?:ый|ий|ой|ая|яя|ое|ее|ые|ие|ого|ему|ому|ым|им|ую|юю)|лети(?:е|я|ю|ем))\b",
                compound, text)
    return text


def _ranges(text):
    """Диапазоны: 2-5 минут, 10-15%, $5-10."""
    # диапазоны 2-5 минут: "от двух до пяти минут"
    def num_range(m):
        a, b = int(m.group(1)), int(m.group(2))
        nxt = text[m.end():].lstrip()
        gender = "f" if FEMININE.match(nxt) else "m"
        case = _case_before(text, m.start())
        if case != "nominative":
            return f"{cardinal(a, case, gender)} - {cardinal(b, case, gender)}"
        if re.match(r"[а-яё]", nxt) or re.search(r"\b(в|на|по)\s*$", text[:m.start()]):
            return f"{cardinal(a, gender=gender)} - {cardinal(b, gender=gender)}"
        return f"от {cardinal(a, 'genitive', gender)} до {cardinal(b, 'genitive', gender)}"

    # диапазон с единицей: 10-15%, 2-3 км, $5-10 - единица раскрывается по второму числу
    def unit_range(m, key):
        a, b = int(m.group("a")), int(m.group("b"))
        case = _case_before(text, m.start())
        dot = _sentence_end(text, m.end(), m.group(0))
        return f"{cardinal(a, case, UNITS[key][0])} - {_unit_phrase(b, key, case)}{dot}"

    # 20%-30%, 2 км - 3 км: единица у обоих чисел - как 20-30% (#148)
    text = _sub(rf"(?<![\w.,-])(\d+)\s*({UNIT_RE})[-–—](\d+)\s*\2(?=\.|(?![\w/]))", r"\1-\3\2", text,
                flags=re.I)
    text = _sub(rf"(?<![\w.,-])(?P<a>\d+)\s*[-–—]\s*(?P<b>\d+)\s*(?P<unit>{UNIT_RE})(?:\.|(?![\w/]))",
                  lambda m: unit_range(m, m.group("unit").lower()), text, flags=re.I)
    text = _sub(rf"(?P<unit>[{re.escape(CURRENCY_SIGNS)}])\s?(?P<a>\d+)\s*[-–—]\s*(?P<b>\d+)(?![\w.,]\d)",
                  lambda m: unit_range(m, m.group("unit")), text)
    text = _sub(r"(?<![\w.,-])(\d+)\s*[-–—]\s*(\d+)(?![\w.,]\d)", num_range, text)
    return text


def _currency_signs(text):
    """Знак валюты перед числом: $20, $5 млн."""
    # $5 млн - пять миллионов долларов, $20 - двадцать долларов
    signs = f"[{re.escape(CURRENCY_SIGNS)}]"
    # число - с группами разрядов ($1 000 000), но без пробела после него: иначе знак переносился за пробел и
    # слипался со следующим словом, "$100 и всё" - "сто $и всё" (#206)
    number = r"(\d{1,3}(?:[  ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
    text = _sub(rf"({signs})\s?{number}\s*(тыс|млн|млрд)\.?(?!\w)",
                  lambda m: f"{m.group(2)} {m.group(3)}. {UNITS[m.group(1)][3]}"
                            f"{_sentence_end(m.string, m.end(), m.group(0))}", text)
    # €-5 - минус пять евро: минус - перед числом, знак - после (#207)
    text = _sub(rf"({signs})\s?([-−]?){number}", r"\2\3 \1", text)
    return text


def _with_units(text):
    """Числа с единицами: 15%, 1500 руб., 2,5 млн руб., -5°C."""
    # числа с единицами: 15%, 1500 руб., 2,5 млн руб., -5°C
    def with_unit(m):
        sign, raw, unit = m.group(1), m.group(2).replace(" ", "").replace(",", "."), m.group(3)
        key = unit.lower().rstrip(".")
        gender, _one, few, many, frac = UNITS[key]
        value = float(raw) if "." in raw else int(raw)
        case = _case_of(text, m.start(), value)
        prefix = "минус " if sign else ""
        dot = _sentence_end(text, m.end(), m.group(0))
        whole_raw, _, decimals = raw.partition(".")
        if key in SUBUNITS and len(decimals) == 2:  # сумма с копейками или центами
            # падеж - у каждого числа свой: "по 1,50 руб." - "по одному рублю пятьдесят копеек"
            whole, cents = int(whole_raw), int(decimals)
            parts = [_unit_phrase(whole, key, _case_of(text, m.start(), whole))] if whole else []
            if cents or not parts:
                parts.append(_unit_phrase(cents, SUBUNITS[key], _case_of(text, m.start(), cents)))
            return f"{prefix}{' '.join(parts)}{dot}"
        if isinstance(value, float):
            half = value - int(value) == 0.5  # полтора, два с половиной - как "два": белорусских рубля
            whole = int(value)  # пять с половиной килограммов, два с половиной килограмма (#148)
            if not half:
                noun = frac
            elif case == "genitive" and whole > 1:
                noun = many
            elif case in ("nominative", "accusative") and whole:
                noun = plural(whole, few, few, many)
            else:  # "к пяти с половиной килограмма" - как было: дательной формы у единиц нет
                noun = few
            return f"{prefix}{_accusative_fraction(fraction(value, gender, case), text[:m.start()])} {noun}{dot}"
        return f"{prefix}{_unit_phrase(value, key, case)}{dot}"

    text = _sub(rf"(?<![\w.])([-−])?((?:\d{{1,3}}(?:[  ]\d{{3}})+|\d+)(?:[.,]\d+)?)\s*({UNIT_RE})(?:\.|(?![\w/]))",
                  with_unit, text, flags=re.I)
    return text


def _seconds_and_rubles(text):
    """Секунды в конце фразы и рубли после прочитанного разряда."""
    # "с" - секунды только в конце фразы: "0.25 с", но не "40 с Кириллом"
    def seconds(m):
        raw = m.group(1).replace(",", ".")
        if "." in raw:
            return f"{fraction(float(raw), 'f')} секунды"
        value = int(raw)
        return f"{cardinal(value, gender='f')} {plural(value, 'секунда', 'секунды', 'секунд')}"

    text = _sub(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*с(?=\s*[.,;:!?)]|\s*$)", seconds, text)
    # единица после уже прочитанного числа: "два миллиона руб.", "десять тысяч км", "сто тысяч $" (#148)
    # рубли после уже прочитанного числа: "два миллиона руб."
    text = _sub(r"(миллион\w*|миллиард\w*|тысяч\w*)\s+(руб|р)\.(?!\w)",
                  lambda m: f"{m.group(1)} рублей{_sentence_end(m.string, m.end(), m.group(0))}", text)
    return text


def _slashes_and_signs(text):
    """Через косую черту (даты, дроби, 24/7), плюс и минус перед числом."""
    # 04/12/2026 - дата
    text = _sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b",
                  lambda m: _date(int(m.group(1)), int(m.group(2)), int(m.group(3)), _date_case(text, m.start()))
                  if 1 <= int(m.group(1)) <= 31 and 1 <= int(m.group(2)) <= 12 else m.group(0), text)
    # 3/4 стакана: простые дроби перед словом
    text = _sub(r"(?<![\w/])([123])/([234])(?![\w/])(?=\s+[а-яё])",
                  lambda m: COMMON_FRACTIONS.get(m.groups(), m.group(0)), text)
    # 50/50, 24/7
    text = _sub(r"\b(\d+)/(\d+)\b", r"\1 на \2", text)
    text = _sub(r"(?<![\w\d])\+(?=\d)", "плюс ", text)
    # 25:70, 1:2 - не время (его уже прочитали): счёт или отношение, двоеточие не читается (#207)
    text = _sub(r"(?<=\d):(?=\d)", " ", text)
    # минус перед числом
    text = _sub(r"(?<![\w\d])[-−](\d)", r"минус \1", text)
    return text


def _plain_numbers(text):
    """Остальные числа: согласование с предлогом и родом следующего слова."""
    # остальные числа: согласование с предлогом и родом следующего слова
    def number(m):
        raw = m.group(0).replace(" ", "").replace(" ", "").replace(",", ".")
        try:
            value = float(raw) if "." in raw else int(raw)
        except ValueError:
            return m.group(0)
        before = _sub(r"\d+\.\d+\s*[-–—]\s*$", "", text[:m.start()])  # Python 3.10-3.14
        if "." in m.group(0) and (DOTTED_BEFORE.search(before) or DOTTED_ZERO.fullmatch(m.group(0))):
            return _dotted(raw)
        if isinstance(value, float):
            words = fraction(value, "f" if FEMININE.match(text[m.end():].lstrip()) else "m", _case_before(text, m.start()))
            return _accusative_fraction(words, text[:m.start()])
        if (raw.startswith("0") and len(raw) > 1) or len(raw) > 15:
            return _digit_words(raw)  # код с ведущими нулями, номер счёта - по цифрам
        nxt = text[m.end():].lstrip()
        case = _case_of(text, m.start(), value, nxt)
        after = _case_after(value, nxt)
        if case == "nominative" or after in ("instrumental", "dative", "prepositional"):
            case = after or case
        noun = (re.findall(r"[а-яё]+", nxt[:40].lower()) or [""])[0] if re.match(r"[а-яё]", nxt.lower()) else ""
        if case == "nominative" and re.search(r"\b(в|во|на|о|об|при)\s*$", text[:m.start()]) and noun.endswith("е") \
                and noun not in COMPARATIVES and value % 10 == 1 and value % 100 != 11:
            case = "prepositional"  # в 1 файле
        gender = "f" if FEMININE.match(nxt) else ("n" if NEUTER.match(nxt) and value % 10 == 1 else "m")
        if case == "dative" and gender == "m" and value % 10 == 1 and re.search(r"[^у]е$", noun):
            gender = "f"  # по 1 таблетке
        last, tens = value % 10, value % 100
        if gender == "m" and case in ("nominative", "accusative") and noun not in NOT_NOUN | MASCULINE_A \
                and not re.search(r"(ому|ему)$|^\w{3,}[аяиеыуо]л[аио]$", noun):  # "написала" - глагол
            # род по окончанию: "1 ссылка", "1 ссылку", "2 ссылки" - женский
            if last == 1 and tens != 11 and re.search(r"[аяую]$", noun):
                gender, case = "f", ("accusative" if re.search(r"[ую]$", noun) else case)
            elif 2 <= last <= 4 and not 12 <= tens <= 14 and re.search(r"[ыи]$", noun):
                gender = "f"
        return cardinal(value, case, gender)

    text = _sub(r"(?<![\w.])\d{1,3}(?:[  ]\d{3})+(?:[.,]\d+)?(?![\d])|(?<![\w])\d+(?:[.,]\d+)?", number, text)
    return text


# шаги по порядку: каждый читает текст, который оставили предыдущие
NUMBER_STEPS = (_per_units, _dotted_thousands, _percent_adjectives, _codes_and_signs, _scaled_units, _durations, _iso_dates,
                _dot_times, _short_cases, _dotted_dates, _days_of_month,
                _month_years, _years, _clock, _versions,
                _ordinal_suffixes, _compounds, _ranges, _currency_signs,
                _with_units, _seconds_and_rubles, _slashes_and_signs, _plain_numbers)


def _numbers(text):
    for step in NUMBER_STEPS:
        text = step(text)
    return text


# --- аббревиатуры и латиница -----------------------------------------------

RU_LETTERS = {
    "А": "а", "Б": "бэ", "В": "вэ", "Г": "гэ", "Д": "дэ", "Е": "е", "Ё": "ё", "Ж": "жэ", "З": "зэ",
    "И": "и", "Й": "й", "К": "кэ", "Л": "эл", "М": "эм", "Н": "эн", "О": "о", "П": "пэ", "Р": "эр",
    "С": "эс", "Т": "тэ", "У": "у", "Ф": "эф", "Х": "ха", "Ц": "цэ", "Ч": "чэ", "Ш": "ша", "Щ": "ща",
    "Ъ": "", "Ы": "ы", "Ь": "", "Э": "э", "Ю": "ю", "Я": "я",
}
EN_LETTERS = {
    "A": "эй", "B": "би", "C": "си", "D": "ди", "E": "и", "F": "эф", "G": "джи", "H": "эйч", "I": "ай",
    "J": "джей", "K": "кей", "L": "эл", "M": "эм", "N": "эн", "O": "оу", "P": "пи", "Q": "кью", "R": "ар",
    "S": "эс", "T": "ти", "U": "ю", "V": "ви", "W": "дабл ю", "X": "икс", "Y": "уай", "Z": "зед",
}
RU_VOWELS = set("АЕЁИОУЫЭЮЯ")

# Частые английские слова и названия в рабочей речи - как их говорят по-русски.
ENGLISH = {
    "kafka": "кафка", "kubernetes": "кубернетис", "k8s": "кубернетис", "docker": "докер",
    "gitlab": "гитлаб", "github": "гитхаб", "git": "гит", "jira": "джира", "confluence": "конфлюенс",
    "postgresql": "постгрес", "postgres": "постгрес", "mysql": "май эс кью эль", "oracle": "оракл",
    "redis": "редис", "mongodb": "монго ди би", "mongo": "монго", "elasticsearch": "эластик",
    "elastic": "эластик", "kibana": "кибана", "grafana": "графана", "prometheus": "прометеус",
    "loki": "локи", "argo": "арго", "helm": "хелм", "nginx": "энджинкс", "linux": "линукс",
    "windows": "виндоус", "macos": "мак о эс", "android": "андроид", "ios": "ай о эс",
    "java": "джава", "kotlin": "котлин", "python": "пайтон", "javascript": "джаваскрипт",
    "typescript": "тайпскрипт", "go": "гоу", "golang": "голанг", "rust": "раст", "scala": "скала",
    "spring": "спринг", "boot": "бут", "react": "реакт", "angular": "ангуляр", "vue": "вью",
    "node": "нода", "nodejs": "нода", "gradle": "грэдл", "maven": "мейвен", "npm": "эн пи эм",
    "json": "джейсон", "yaml": "ямл", "xml": "икс эм эль", "html": "эйч ти эм эль", "css": "си эс эс",
    "sql": "эс кью эль", "rest": "рест", "graphql": "граф кью эль", "grpc": "джи ар пи си",
    "http": "эйч ти ти пи", "https": "эйч ти ти пи эс", "url": "ю ар эл", "dns": "ди эн эс",
    "vpn": "ви пи эн", "ssh": "эс эс эйч", "ssl": "эс эс эль", "tls": "ти эл эс",
    "ok": "окей", "okay": "окей", "hi": "хай", "hello": "хеллоу", "bye": "бай", "yes": "йес",
    "no": "ноу", "deadline": "дедлайн", "deploy": "деплой", "release": "релиз", "merge": "мёрдж",
    "request": "реквест", "pull": "пулл", "push": "пуш", "commit": "коммит", "branch": "бранч",
    "master": "мастер", "main": "мейн", "develop": "девелоп", "dev": "дев", "prod": "прод",
    "stage": "стейдж", "staging": "стейджинг", "test": "тест", "tests": "тесты", "review": "ревью",
    "feature": "фича", "bug": "баг", "fix": "фикс", "hotfix": "хотфикс", "backlog": "бэклог",
    "sprint": "спринт", "daily": "дейли", "standup": "стендап", "scrum": "скрам", "kanban": "канбан",
    "team": "тим", "lead": "лид", "teamlead": "тимлид", "frontend": "фронтенд", "backend": "бэкенд",
    "devops": "девопс", "qa": "кью эй", "ui": "ю ай", "ux": "ю икс", "api": "эй пи ай",
    "sdk": "эс ди кей", "cli": "си эл ай", "ci": "си ай", "cd": "си ди", "pipeline": "пайплайн",
    "job": "джоба", "runner": "раннер", "cache": "кэш", "server": "сервер", "client": "клиент",
    "cloud": "клауд", "service": "сервис", "microservice": "микросервис", "database": "дата бейс",
    "framework": "фреймворк", "library": "лайбрари", "plugin": "плагин", "token": "токен",
    "login": "логин", "password": "пароль", "email": "имейл", "mail": "мейл", "chat": "чат",
    "bot": "бот", "telegram": "телеграм", "slack": "слак", "zoom": "зум", "teams": "тимс",
    "meet": "мит", "google": "гугл", "yandex": "яндекс", "microsoft": "майкрософт", "apple": "эппл",
    "openai": "оупен эй ай", "chatgpt": "чат джи пи ти", "gpt": "джи пи ти", "claude": "клод",
    "anthropic": "антропик", "llm": "эл эл эм", "ai": "эй ай", "copilot": "копайлот",
    "agent": "агент", "agents": "агенты", "prompt": "промпт", "skill": "скилл",
    "user": "юзер", "users": "юзеры", "by": "бай", "get": "гет", "set": "сет", "null": "налл",
    "true": "тру", "false": "фолс", "none": "нан", "list": "лист", "map": "мап", "string": "стринг",
    "int": "инт", "value": "вэлью", "key": "ки", "name": "нейм", "data": "дата", "file": "файл",
    "type": "тайп", "class": "класс", "method": "метод", "error": "эррор", "exception": "эксепшн",
    "timeout": "таймаут", "config": "конфиг", "settings": "сеттингс", "install": "инсталл",
    "tool": "тул", "run": "ран", "start": "старт", "stop": "стоп", "status": "статус", "check": "чек",
    "health": "хелс", "ready": "рэди", "done": "дан", "new": "нью", "info": "инфо", "home": "хоум",
    "page": "пейдж", "view": "вью", "app": "апп", "web": "веб", "site": "сайт", "link": "линк",
    "open": "оупен", "save": "сейв", "load": "лоуд", "send": "сенд", "read": "рид", "write": "райт",
    "mode": "мод", "env": "энв", "version": "вёршн", "wifi": "вайфай", "wi": "вай", "fi": "фай",
    "e": "и", "arm": "арм", "say": "сэй", "live": "лайв",
    "record": "рекорд", "transcribe": "транскрайб", "speakers": "спикеры", "voices": "войсы",
    "cluster": "кластер", "public": "паблик", "publish": "паблиш",
    "button": "баттон", "number": "намбер", "summary": "саммари", "but": "бат", "cut": "кат",
    "hub": "хаб", "bus": "бас", "trust": "траст", "just": "джаст", "lunch": "ланч", "puzzle": "пазл",
    "medium": "медиум", "large": "лардж", "small": "смол", "tiny": "тайни", "base": "бейс",
    "ru": "ру", "com": "ком", "org": "орг", "net": "нет", "io": "ай о",
    "code": "код", "case": "кейс", "build": "билд", "message": "месседж", "office": "офис",
    "already": "олреди", "happy": "хэппи", "path": "пас", "flow": "флоу", "workflow": "воркфлоу",
    "details": "дитейлс", "search": "сёрч", "smoke": "смоук", "title": "тайтл", "fail": "фейл",
    "failed": "фейлд", "success": "саксесс", "customer": "кастомер", "notes": "ноутс",
    "bormo": "бормо", "bormotograf": "бормотограф", "piper": "пайпер", "silero": "силеро", "gigaam": "гигаам",
    "whisper": "виспер", "sherpa": "шерпа", "onnx": "оникс", "uv": "ю ви", "pip": "пип",
    "readme": "ридми", "todo": "туду", "wiki": "вики", "online": "онлайн", "offline": "офлайн",
    "update": "апдейт", "upgrade": "апгрейд", "download": "даунлоад", "upload": "аплоад",
    "debug": "дебаг", "log": "лог", "logs": "логи", "trace": "трейс", "monitoring": "мониторинг",
    "dashboard": "дашборд", "alert": "алерт", "incident": "инцидент", "support": "саппорт",
    "manager": "менеджер", "product": "продакт", "project": "проект", "owner": "оунер",
    "s3": "эс три", "aws": "эй дабл ю эс", "gcp": "джи си пи", "azure": "ажур", "id": "ай ди",
    "pdf": "пэ дэ эф", "excel": "эксель", "word": "ворд", "powerpoint": "пауэрпоинт",
    "mvp": "эм ви пи", "cr": "си ар", "etrn": "ЭТрН", "py": "пай", "md": "эм ди", "txt": "тэ икс тэ",
    "adoc": "эй док", "sh": "эс эйч", "js": "джей эс", "ts": "ти эс",
}

# Правила чтения английских слов, которых нет в словаре: сначала сочетания букв.
EN_RULES = [
    ("tion", "шн"), ("sion", "жн"), ("ough", "оу"), ("igh", "ай"), ("sch", "ск"), ("tch", "ч"),
    ("yu", "ю"), ("ui", "и"), ("oa", "оу"),
    ("dge", "дж"), ("sh", "ш"), ("ch", "ч"), ("th", "т"), ("ph", "ф"), ("wh", "в"), ("ck", "к"),
    ("qu", "кв"), ("ee", "и"), ("ea", "и"), ("oo", "у"), ("ou", "ау"), ("ow", "оу"), ("ai", "ей"),
    ("ay", "ей"), ("ey", "ей"), ("oi", "ой"), ("oy", "ой"), ("au", "о"), ("aw", "о"), ("er", "ер"),
    ("ng", "нг"), ("ce", "се"), ("ci", "си"), ("cy", "си"), ("ge", "дже"), ("gi", "джи"),
    ("a", "а"), ("b", "б"), ("c", "к"), ("d", "д"), ("e", "е"), ("f", "ф"), ("g", "г"), ("h", "х"),
    ("i", "и"), ("j", "дж"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"),
    ("q", "к"), ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"), ("v", "в"), ("w", "в"), ("x", "кс"),
    ("y", "и"), ("z", "з"),
]


def _spell(word, letters, sep=""):
    return sep.join(letters.get(ch, ch) for ch in word.upper())


def _pronounceable_ru(word):
    """Аббревиатура, которую говорят словом (ГОСТ, ВУЗ, ОМОН), а не по буквам (ЖКУ, СФО)."""
    if len(word) < 3:
        return False
    upper = word.upper()
    first_vowel = next((i for i, ch in enumerate(upper) if ch in RU_VOWELS), None)
    if first_vowel is None or first_vowel > 1:
        return False
    clusters = re.findall(r"[^АЕЁИОУЫЭЮЯ]+", upper)
    return all(len(c) <= 2 for c in clusters) and sum(ch in RU_VOWELS for ch in upper) * 4 >= len(upper)


# Обычные слова, которые пишут заглавными для выделения ("Я НЕ менял", "СТОП", "ЭТО важно"):
# их читать словами. Предлогов из двух букв здесь нет: "ПО", "ОТ", "ТО" - ещё и аббревиатуры.
SHOUTED = {word: word for word in """
не да но он мы вы ты ни ну же ли бы что кто где всё все вся это эта эти этот как так там тут тот
для без при про над под три два сто стоп срочно важно нужно нельзя можно очень только сейчас всегда
здесь тогда когда чтобы ничего нигде никто зачем почему потому точно строго прямо сразу снова просто
лучше хуже больше меньше плохо хорошо быстро
""".split()}
SHOUTED["ок"] = "окей"

CONSONANTS = "bcdfghjklmnpqrstvwxz"


def _transliterate(word):
    """Английское слово русскими буквами по упрощённым правилам чтения."""
    w = word.lower()
    vowels = len(re.findall(r"[aeiouy]+", _sub(r"e$", "", w)))  # слоги, без немого e
    # окончания: -ed (failed, skipped, tested), -age (message), -ice (office)
    tail = ""
    m = re.match(rf"^(.*[{CONSONANTS}aeiouy])ed$", w)
    if m and len(w) > 4:
        stem = m.group(1)
        tail = "ед" if stem[-1] in "td" else ("т" if stem[-1] in "pkcfsx" or stem.endswith(("ch", "sh")) else "д")
        # немое e основы (replace-d, use-d) - только после одной гласной и одной согласной
        w = stem + ("e" if re.search(rf"(^|[{CONSONANTS}])[aeiou][{CONSONANTS}]$", stem) else "")
    if vowels > 1 and w.endswith("age"):
        w, tail = w[:-3], "идж" + tail
    elif vowels > 1 and w.endswith("ice"):
        w, tail = w[:-3], "ис" + tail
    # немое e удлиняет гласную перед одной согласной: case, time, note, cute
    m = re.search(rf"([aeiou])([{CONSONANTS}])e(s?)$", w)
    if m and len(w) > 3:
        long = {"a": "ay", "e": "ee", "i": "igh", "o": "ow", "u": "yu"}[m.group(1)]
        consonant = {"c": "s", "g": "j"}.get(m.group(2), m.group(2))  # replace, page
        w = w[:m.start()] + long + consonant + m.group(3)
    elif w.endswith("e") and len(w) > 3:
        w = w[:-1]
    w = _sub(rf"([{CONSONANTS}])\1", r"\1", w)  # двойные согласные
    out = []
    if w.startswith("e"):  # enter, edit: э
        out.append("э")
        w = w[1:]
    i = 0
    while i < len(w):
        # u перед двумя согласными или согласной в конце - "а": customer, success, cut
        if w[i] == "u" and (i == 0 or w[i - 1] not in "aeioq") and \
                re.match(rf"[{CONSONANTS}]([{CONSONANTS}]|$)", w[i + 1:i + 3]) and not w.startswith("yu", i - 1):
            out.append("а")
            i += 1
            continue
        for src, dst in EN_RULES:
            if w.startswith(src, i):
                out.append(dst)
                i += len(src)
                break
        else:
            out.append(w[i])
            i += 1
    return "".join(out) + tail


def _latin(word):
    low = word.lower()
    if low in ENGLISH:
        return ENGLISH[low]
    # CamelCase и склеенные части: GitLabRunner -> гитлаб раннер
    parts = re.findall(r"[A-Z]{2,}(?=[A-Z][a-z]|\b|\d)|[A-Z]?[a-z]+|[A-Z]+|\d+", word)
    if len(parts) > 1:
        return " ".join(_latin(p) if not p.isdigit() else p for p in parts)
    if (word.isupper() and len(word) <= 6) or not re.search(r"[aeiouyAEIOUY]", word):
        return _spell(word, EN_LETTERS, " ")
    if len(word) == 1:
        return EN_LETTERS.get(word.upper(), word)
    return _transliterate(word)


def _words(text):
    # имена файлов: tts.py -> tts точка py
    text = _sub(r"\b(\w+)\.([A-Za-z]{1,5})\b(?!\.\w)", r"\1 точка \2", text)

    def latin(m):
        return _latin(m.group(0))

    text = _sub(r"[A-Za-z][A-Za-z0-9']*", latin, text)

    def cyrillic_abbr(m):
        word = m.group(0)
        if word.lower() in SHOUTED:  # "Я НЕ менял": выделение, а не аббревиатура
            return SHOUTED[word.lower()]
        if _pronounceable_ru(word):
            return word.lower()
        return _spell(word, RU_LETTERS)

    # ЖКУ, МФЦ, ЭТрН: от двух заглавных, все буквы кириллица
    text = _sub(r"\b(?=\w*[А-ЯЁ]\w*[А-ЯЁ])[А-ЯЁа-яё]{2,6}\b",
                  lambda m: cyrillic_abbr(m) if sum(ch.isupper() for ch in m.group(0)) >= 2 and
                  not m.group(0)[1:].islower() else m.group(0), text)
    return text


ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}


def _roman(s):
    total, prev = 0, 0
    for ch in reversed(s):
        v = ROMAN[ch]
        total += -v if v < prev else v
        prev = max(prev, v)
    return total


def _romans(text):
    # XIX век, в XX веке
    def century(m):
        case = {"век": "nominative", "века": "genitive", "веке": "prepositional", "веком": "instrumental",
                "веку": "dative"}[m.group(2)]
        return f"{ordinal(_roman(m.group(1)), case)} {m.group(2)}"

    text = _sub(r"\b([IVXLC]{1,6})\s+(века|веке|веком|веку|век)\b", century, text)

    # IV квартал, во II полугодии, III этап, II-III этап: порядковое по слову после него (#150);
    # одна X или V перед словом - буква: "X раздел"
    roman = r"(?=[IVXL]+\b)(?!(?:X|V)\b)L?X{0,3}(?:IX|IV|V?I{0,3})(?<=[IVXL])"
    span = rf"({roman})(?:\s*[-–—]\s*({roman}))?"

    def numbers(m, first, second, case, gender):
        a = ordinal(_roman(m.group(first)), case, gender)
        return f"{a} - {ordinal(_roman(m.group(second)), case, gender)}" if m.group(second) else a

    def counted(m):
        form = _counted_form(m.group(3))
        return f"{numbers(m, 1, 2, form[1], form[0])} {m.group(3)}" if form else m.group(0)

    text = _sub(rf"\b{span}\s+([а-яёА-ЯЁ]+)\b", counted, text)

    # глава IV, в разделе II, Таблица I, Пётр I, при Петре I, Екатерина II, Карл V, Иоанн XXII
    any_roman = r"(?=[IVXL]+\b)L?X{0,3}(?:IX|IV|V?I{0,3})(?<=[IVXL])"

    lettered = _lettered_nouns(text)

    def after_word(m):
        word = m.group(1)
        single_letter = m.group(2) in SINGLE_ROMAN and not m.group(3)
        name = _is_name(word)
        form = _counted_form(word) or _document_form(word) or (_name_form(word) if name else None)
        # одна I, X или V - буква ("класс X", "в группе X", "Голос I"), а число - после имени ("Карл V")
        # и в заголовке ("Раздел V", "Глава X"); у слова, после которого в тексте уже есть буква,
        # - тоже буква: "Вариант I и вариант V" (#241)
        if single_letter and not name and (_reads_single_as_letter(word, form) or word.lower() in lettered):
            return m.group(0)
        if form is None:  # другое слово с заглавной: "Задача I" - первая
            if not word[0].isupper():
                return m.group(0)
            form = _ending_gender(word), "nominative"
        return f"{word} {numbers(m, 2, 3, form[1], form[0])}"

    text = _sub(rf"\b([А-Яа-яЁё]+)\s+({any_roman})(?:\s*[-–—]\s*({any_roman}))?\b", after_word, text)
    return text



# одиночные римские цифры, которые чаще бывают буквой: "класс X", "голос I"
SINGLE_ROMAN = ("I", "V", "X")


def _reads_single_as_letter(word, form):
    """Одиночная I, V или X после слова - буква, если это не заголовок вида "Глава X" (слово с заглавной и номером)."""
    return not (form and word[0].isupper())


def _lettered_nouns(text):
    """Слова (в нижнем регистре), после которых в тексте стоит одиночная латинская буква, читаемая буквой.

    "Вариант A", "вариант V" - буквы; по ним "Вариант I" в том же тексте - тоже буква (#241)."""
    lettered = set()
    for m in re.finditer(r"\b([А-Яа-яЁё]+)\s+([A-Z])\b", text):
        word, letter = m.groups()
        if _is_name(word):
            continue
        if letter not in ROMAN or (letter in SINGLE_ROMAN and _reads_single_as_letter(word, _single_form(word))):
            lettered.add(word.lower())
    return lettered


def _single_form(word):
    return _counted_form(word) or _document_form(word)


# документы и слова с номером после них: "Рисунок I", "Олимпиада XXII" - именительный, род по окончанию
DOCUMENT_NOUNS = {"рисунок", "олимпиада", "цивилизация"}


def _ending_gender(word):
    """Род слова в именительном по окончанию: таблица, приложение, рисунок."""
    word = word.lower()
    return "f" if word.endswith(("а", "я")) else "n" if word.endswith(("е", "о")) else "m"


def _document_form(word):
    if word.lower() not in DOCUMENT_NOUNS:
        return None
    return _ending_gender(word), "nominative"


# мужские имена с номером (по основе): только у них род и падеж - по окончанию ("Петра I" - первого)
MALE_NAMES = ("пётр", "петр", "иван", "иоанн", "никола", "александр", "павел", "павл", "васили", "дмитри", "лжедмитри",
              "фёдор", "федор", "алексе", "алекси", "карл", "людовик", "генрих", "георг", "эдуард", "вильгельм",
              "фридрих", "ричард", "филипп", "яков", "лев", "льв", "григори", "иннокенти", "климент", "бенедикт", "пи",
              "владимир", "ярослав", "святослав", "изяслав", "всеволод", "мстислав", "игор", "юри", "георги",
              "наполеон", "франциск", "леопольд", "густав", "иосиф", "фердинанд", "стефан", "рамзес", "дари",
              "сулейман", "карлос", "константин", "михаил", "борис", "олег", "андре", "давид", "роман", "хуан",
              "мехмед", "селим", "оттон", "конрад", "сигизмунд", "казимир", "болеслав", "владислав", "ян", "эрик",
              "олаф", "харальд", "кристиан", "фредерик", "виктор", "умберто", "павел", "пий", "урбан", "лео")
NAME_ENDINGS = ("", "а", "у", "ом", "е", "я", "ю", "ем", "й", "ь", "ей", "ём")


def _is_name(word):
    """Имя с номером: Пётр, Петра, Николаю, Екатерина, Анну."""
    lower = word.lower()
    if not word[0].isupper():
        return False
    stems = (*MALE_NAMES, *FEMALE_NAMES)
    return any(lower.startswith(stem) and lower[len(stem):] in NAME_ENDINGS + ("ы", "и", "ой", "ою", "ия", "ию", "ии",
                                                                              "ья", "ью", "ье", "ьи", "ией")
               for stem in stems)


# слова после римского числа: (основа, род, {окончание: падеж})
_M = {"": "nominative", "а": "genitive", "у": "dative", "ом": "instrumental", "е": "prepositional"}
_F = {"а": "nominative", "ы": "genitive", "у": "accusative", "ой": "instrumental", "е": "prepositional"}
_F_SOFT = {"ь": "nominative", "и": "genitive", "ью": "instrumental"}
_N = {"е": "nominative", "я": "genitive", "ю": "dative", "ем": "instrumental", "и": "prepositional"}
_F_I = {"я": "nominative", "и": "genitive", "ю": "accusative", "ей": "instrumental"}  # линия, статья
_F_G = {"а": "nominative", "и": "genitive", "у": "accusative", "ой": "instrumental", "е": "prepositional"}  # книга
_SOFT_M = {"ь": "nominative", "я": "genitive", "ю": "dative", "ем": "instrumental", "е": "prepositional"}
ROMAN_NOUNS = [("квартал", "m", _M), ("этап", "m", _M), ("раздел", "m", _M), ("класс", "m", _M),
               ("созыв", "m", _M), ("съезд", "m", _M), ("уровн", "m", {"ь": "nominative", "я": "genitive",
                                                                     "е": "prepositional", "ю": "dative"}),
               ("глав", "f", _F), ("групп", "f", _F), ("част", "f", _F_SOFT), ("степен", "f", _F_SOFT),
               ("категори", "f", {"я": "nominative", "и": "genitive", "ю": "accusative", "ей": "instrumental"}),
               ("полугоди", "n", _N), ("тысячелети", "n", _N),
               ("уровень", "m", {"": "nominative"}), ("сезон", "m", _M), ("эпизод", "m", _M), ("акт", "m", _M), ("блок", "m", _M), ("корпус", "m", _M),
               ("разряд", "m", _M), ("ранг", "m", _M), ("сорт", "m", _M), ("тип", "m", _M), ("род", "m", _M),
               ("вариант", "m", _M), ("пункт", "m", _M), ("модул", "m", _SOFT_M),
               ("порядк", "m", {"а": "genitive", "у": "dative", "ом": "instrumental", "е": "prepositional"}),
               ("сцен", "f", _F), ("книг", "f", _F_G), ("фаз", "f", _F), ("стади", "f", _F_I), ("лекци", "f", _F_I),
               ("лини", "f", _F_I), ("сери", "f", _F_I), ("верси", "f", _F_I), ("стать", "f", _F_I),
               ("таблиц", "f", _F), ("задач", "f", _F_G), ("форм", "f", _F), ("схем", "f", _F),
               ("действи", "n", _N), ("уравнени", "n", _N), ("приложени", "n", _N)]


def _counted_form(word):
    """(род, падеж) слова из ROMAN_NOUNS или None."""
    word = word.lower()
    for stem, gender, endings in ROMAN_NOUNS:
        if word.startswith(stem) and word[len(stem):] in endings:
            return gender, endings[word[len(stem):]]
    return None


# женские имена с номером (по основе): по окончанию их не отличить от мужских в родительном
# ("Василия", "Якова") и от слов
FEMALE_NAMES = ("екатерин", "елизавет", "анн", "мари", "виктори", "изабелл", "клеопатр", "тамар", "ольг",
                "софь", "софи", "евдоки", "наталь", "елен", "ирин", "маргарит", "луиз", "жанн", "анастаси",
                "христин", "кристин", "беатрис", "мэри", "джейн", "матильд", "вильгельмин", "маргрет", "юлиан")


def _name_form(name):
    """(род, падеж) имени по окончанию: Пётр, Петра, Петре; Екатерина, Екатерины, Екатерине."""
    lower = name.lower()
    feminine = lower.startswith(FEMALE_NAMES)
    if feminine:
        for ending, case in (("ой", "instrumental"), ("ей", "instrumental"), ("а", "nominative"), ("я", "nominative"),
                             ("ы", "genitive"), ("у", "accusative"), ("ю", "accusative"), ("е", "prepositional"),
                             ("и", "genitive")):
            if lower.endswith(ending):
                return "f", case
    for ending, case in (("ом", "instrumental"), ("ем", "instrumental"), ("а", "genitive"), ("я", "genitive"),
                         ("у", "dative"), ("ю", "dative"), ("е", "prepositional")):
        if lower.endswith(ending):
            return "m", case
    return "m", "nominative"


SYMBOLS = [
    (r"\s*(?:->|→|=>|⇒)\s*", ", "), (r"\s*(?:<-|←)\s*", ", "), (r"\s&\s", " и "),
    (r"(?<=\s)\+(?=\s)", "плюс"), (r"(?<=\s)=(?=\s)", "равно"),
    (r"(?<=\s)×(?=\s)", "на"), (r"\s*\|\s*", ", "), (r"[«»\"“”„]", ""), (r"[()\[\]{}]", ", "),
    (r"[_*#^<>]", " "), (r"\b(\w)/(\w)\b", r"\1 \2"), (r"(?<=\w)/(?=\w)", " или "), (r"\s+", " "), (r"\s+([,.!?;:])", r"\1"),
    (r",(\s*,)+", ","), (r"[,;:]+\s*([,;:.!?])", r"\1"), (r"::+", ":"), (r"^[\s,]+", ""),
]


COMPARISONS = {"<=": "меньше или равно", ">=": "больше или равно", "!=": "не равно", "==": "равно",
               "<": "меньше", ">": "больше"}


def _comparisons(text):
    """a<b, x >= 0 - "меньше", "больше или равно", до чисел: "больше пяти" (#207).

    <имя> - заготовка в угловых скобках (перед "<" и после ">" не буква), а не сравнение;
    стрелки -> и <- не трогать.
    """
    text = _sub(r"(?<!\w)<([^<>\n]+)>(?!\w)", r"\1", text)
    return _sub(r"(?<=[\w)])\s*(<=|>=|!=|==|<|>)\s*(?=[\w(]|[-−]\d)",
                lambda m: f" {COMPARISONS[m.group(1)]} ", text)


def speakable(text):
    """Текст, который синтезатор прочитает правильно."""
    text = _strip_markup(text)
    text = _comparisons(text)
    for pattern, words in ABBREVIATIONS:
        # предложение кончается только на "и т.д." и подобных, не на "см." или "т.е."
        if words.startswith(("и ", "так далее")):
            text = _sub(pattern, lambda m, w=words: w + _sentence_end(m.string, m.end(), m.group(0)), text, flags=re.I)
        else:
            text = _sub(pattern, words, text, flags=re.I)
    text = _romans(text)
    # A/B: буквы через косую черту читаются подряд
    text = _sub(r"\b([A-Za-z])/([A-Za-z])\b", r"\1 \2", text)
    # k8s: слова с цифрой внутри - целиком по словарю, пока буквы не отделены от цифр
    text = _sub(r"\b[A-Za-z]+\d+[A-Za-z]+\b", lambda m: ENGLISH.get(m.group(0).lower(), m.group(0)), text)
    text = _sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z]{2})", " ", text)
    # Т2: одна заглавная кириллическая буква и число - буква по названию
    text = _sub(r"\b([А-ЯЁ])(\d+)\b", lambda m: f"{RU_LETTERS[m.group(1)]} {m.group(2)}", text)
    # ETRN-2263, CR39, Q3: буквы отдельно от цифр; 2FA, 3D
    text = _sub(r"\b([23])[DdДд]\b", lambda m: cardinal(int(m.group(1))) + " дэ", text)
    text = _sub(r"\b([A-Za-z]+|[А-Яа-яЁё]{2,})-?(\d+)(?=\b|_)", r"\1 \2", text)
    text = _sub(r"\b(\d+)([A-Za-z]{1,4})\b", r"\1 \2", text)
    text = _sub(r"[~≈]\s*(?=\d)", "примерно ", text)  # до чисел: после них цифр уже нет (#148)
    text = _numbers(text)
    text = _words(text)
    for pattern, words in SYMBOLS:
        text = _sub(pattern, words, text)
    return text.strip()


STRESS_ACUTE = "\u0301"
STRESS_VOWELS = "аеёиоуыэюя"
# плюс - знак ударения только перед русской гласной в слове: 2+2, a + b, C++ и +7 не трогать
STRESS_PLUS = re.compile(rf"(?:(?<=[а-яё])|(?<![\w+]))\+(?=[{STRESS_VOWELS}])", re.I)
STRESS_OVER_VOWEL = re.compile(rf"\+?([{STRESS_VOWELS}]){STRESS_ACUTE}", re.I)


def stress_as_plus(text):
    """Знак ударения над гласной (U+0301) - плюсом перед ней (з+амок): Silero понимает только плюс.

    Знак над гласной Silero молча выбрасывает, и слово звучит с ударением по умолчанию (#242).
    """
    return STRESS_OVER_VOWEL.sub(r"+\1", text)


def without_stress(text):
    """Текст без знаков ударения (з+амок и U+0301 над гласной): слово с обычным ударением, но целиком.

    Piper (espeak-ng) читает плюс словом "плюс", а ударение над гласной не учитывает или
    переносит не туда: "второй" с ним звучит с ударением на "о" первого слога (#242).
    """
    return STRESS_PLUS.sub("", STRESS_OVER_VOWEL.sub(r"\1", text))
