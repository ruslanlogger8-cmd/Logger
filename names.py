"""Женское имя в нике или в имени профиля.

Ищем по трём местам: юзернейм, имя и фамилия в Telegram. Ник обычно склеен
(«annamalik», «nastya_kotik», «Настюша»), поэтому кроме точного совпадения по
слову ловим начало слова: «nastya1234» → «nastya», «настюша» → «настя».

Список нарочно без унисекс-сокращений (Саша, Женя, Валя), чтобы в тему не
летели мужчины.
"""
from __future__ import annotations

import re

# Латиница: русские имена в транслите и распространённые европейские
LATIN_NAMES = """
adelina adel agata aida aigul alena alesya alevtina alexandra aleksandra alice
alicia alina aliya alisa alla albina alsu amelia amina amira anastasia
anastasiya anfisa angela angelina angelika anzhelika anna anya ania antonina
ariadna ariana arianna arina asel asya aurora avelina aza bella bogdana
bronislava camilla carina carolina caroline charlotte chloe christina claire
clara cora daria darya dasha diana dilnaz dina dinara dominika ekaterina elena
eleonora eliana elina eliza elizabeth elizaveta ella elmira elvira emilia
emily emma esmeralda eva evelina evelyn evgenia evgeniya faina fatima
gabriella galina gianna gulnara gulnaz grace hailey hannah harper hazel ilona
inessa inga inna irina iryna isabella isla iveta ivy jana jasmine josephine
julia julie kamila kamilla karina karolina kate katerina katherine katharine
katya kaylee kira klara kristina ksenia kseniya ksusha lada lana larisa laura
leah leila leyla lera lidia lidiya lilia liliya lilya lily liza lola lucy
lydia lyubov lyudmila madelyn madina maia malika margarita margo maria mariya
marina marta martha mary masha maya melissa mia mila milana milena mira
miroslava nadezhda nadya naomi nastya nastia natalia nataliya natasha nelli
nelly nika nina
nora nonna oksana olesya olga olivia olya oxana paulina patricia piper polina
polya quinn radmila raisa regina renata rimma rita roksana rosa rose roza ruby
ruslana sabina sadie samira samantha sandra sara sarah selena serafima serenity
snezhana sofia sofya sofiya sonya sophia sophie stefania stella susanna sveta
svetlana taisia tamara tanya tatiana tatyana tina ulyana uliana ulya vera
veronica veronika victoria viktoria viktoriya vika violetta violet vlada
vladislava valentina valeria valeriya varvara varya vasilisa willow yana
yasmina yaroslava yulia yuliya yulya zarina zhanna zlata zoe zoya
aizhan akmaral ayauzhan altynay bakhyt dinara gauhar gulmira gulnur indira
madina meruert nazgul saltanat sholpan tomiris zhanel zhansaya
lola nilufar sevara shahzoda zilola gulnoza dilnoza malika nodira
anahit ani arevik gayane lusine mariam narine siranush tamar tatevik
adelia amaliya emiliya evangelina karolin ksenia leyla liana milania miroslava
nika nikol regina rushana safiya samira sara sarra taisiya ulyana zarema zulfiya
abigail addison aria aubrey audrey ava bella brooklyn camila claire eleanor
elena ella ellie eloise everly genesis hazel isabel ivy jade jasmine layla
leilani lila lillian luna maeve natalie nova nyla paisley penelope riley
savannah scarlett sienna skylar stella violet zoey
sofi sofie nastenka nastyushka alenka alyona alyonka anyuta arisha ilonka
katyusha kseniya ksyusha lerochka lizonka mashenka mashulya nastyusha
olesya polinka svetka svetlanka tanyusha varyusha veronichka vikulya
yulechka yulianna milashka kroshka lapochka solnyshko
"""

# Кириллица: как имя чаще всего написано в профиле
CYRILLIC_NAMES = """
айжан акмарал алтынай бахыт гаухар гульмира гульнур индира мадина меруерт
назгуль салтанат шолпан томирис жанель жансая нилуфар севара шахзода зилола
гульноза дильноза нодира анаит ани аревик гаяне лусине мариам нарине сирануш
тамар татевик амалия эмилия эвангелина каролина леана лиана милания никол
регина рушана сафия самира сарра таисия зарема зульфия эльвира эльмира
аврора агата ада аделина азиза аида айгуль айна алена алевтина александра
алена алеся алина алиса алия алла альбина альбертина амина амира анастасия
ангелина анжела анжелика анна антонина анфиса ариадна ариана арина ася
аурелия белла богдана валентина валерия ванесса варвара варя василиса вера
вероника виктория виолетта виталина влада владислава галина гульнара дана
дарина дарья даша диана дина динара доминика ева евгения екатерина елена
елизавета земфира зинаида злата зоя иванна илона инга инесса инна ирина
камила камилла карина каролина катерина катя кира клара кристина ксения
ксюша лада лана лариса лейла лера лиана лидия лилия лиля лина лиза линда
любовь людмила магдалина майя малика маргарита марго марианна марина мария
марта марьяна маша мелания мила милана милена мирослава мия надежда надя
наталия наталья настя настюша нелли ника николь нина нонна оксана олеся
ольга оля полина рада радмила раиса регина рената римма рита роза роксана
руслана сабина самира сафия светлана снежана софия софья соня стелла
стефания сюзанна таисия тамара таня татьяна ульяна фаина фатима фарида
элеонора элина эльвира эльмира эмилия эмма юлия юля яна ярослава
агния алевтина алла альбина амелия анжела апполинария аполлинария ариша
асель аиша бэлла василина вика викуля владлена гаяне глафира гузель диляра
доминика ефросинья жанна жасмин злата ирма ия карима кора ксюня лаура леся
лиана ludmila люба людмила мадина маргоша марго марьям мила мирослава
муслима наиля нелля нонна нурия одетта олеся павлина пелагея прасковья
рада разия роксолана румия сабрина саида салима самина сара сафина севиль
селена сима симона софи стася сюзана таира тахмина тереза тина услада
фарида феруза фируза хадижа хава чулпан шахзода эвелина эвелин эдита элла
эльза эния эрика эсмира юна юнона ясмина яся
"""

# Уменьшительные, где основа меняется («Юля» → «Юлька», «Лиза» → «Лизонька»)
CYRILLIC_SHORT = """
аленка алька анька анютка дашка дашуля дашенька иришка ирка ирочка катька
катюша катюха ксюха ксюня ленка леночка лизка лизонька лизуня машка машуля
машенька надюша настюха наташка оксанка олеська полинка светка светик соничка
сонечка танька танюша танечка юлька юлечка юлия юльчик викуля викуся веруня
аринка аришка алинка алиночка ангелинка анюта варька варюша владка галка
дианка евка женька жека зойка иринка камилка каринка кристинка ксенька
лерка лерочка лизка лилька люська марго маришка маруся машка милка нинка
олька полька регинка ритка ритуля сашка снежка сонька софийка танюха
тонька ульянка юлианна юляша яна янка янчик ясечка
"""

# Прямые указания на девушку в нике или в «о себе»
FEMALE_WORDS = """
girl girls girly baby babe queen princess kitty kitten bunny doll barbie
mommy mama sister daughter wifey miss lady madam
девочка девушка девчонка малышка принцесса королева кошечка киса зайка
сестра дочь дочка жена мама мамочка красотка милашка куколка
"""

# Прямые указания на мужчину: одно такое слово отменяет женское совпадение
MALE_WORDS = """
boy boys man men guy guys bro brother husband daddy dad father son king sir
mister mr dude papa
парень пацан мужчина мужик бро брат братан муж папа папочка отец сын дед
дядя король господин
"""

# Женские значки в имени и «о себе»: у девушек они стоят чаще, чем у кого-либо
FEMALE_EMOJI = "🌸🌷🌺🌹💐🎀👑👸💅💄💋💖💕💗🩷🦋🧸🍒🍓🐱🐰✨"

# Слова, которые начинаются как женское имя, но женскими не являются:
# Влад (от «Влада»), Руслан (от «Руслана»), «наставник» (от «Настя») и такое же.
NOT_FEMALE = """
vlad vladislav vladimir ruslan rustam roman romario marat maratik marsel
dinamit dinar din veranda verandah annual anton antony antonio nastavnik
mirel milan milano milord karim karen valera valeriy valeriu vitaly vitalik
влад владислав владимир руслан рустам роман ромарио марат марсель
динамит динар веранда антон антонио наставник наставники милан милорд
валера валерий виталя виталик карим карен
yaroslav miroslav svyatoslav stanislav bronislav
ярослав мирослав святослав станислав бронислав
"""


# Мужские русские имена в транслите: для женского фильтра они не нужны, а вот
# «продавец русскоязычный» ими и определяется.
MALE_LATIN = """
aleksandr alexander alexey aleksey albert anatoly andrey andrei anton arkady
artem artyom arseny bogdan boris daniil danila danil david denis dmitry dmitriy
edik edward egor evgeny fedor fyodor gennady georgy gleb grigory igor ilya
innokenty ivan kirill konstantin lev leonid makar maksim maxim marat mark
matvey mikhail miroslav nikita nikolay oleg pavel petr pyotr platon prokhor
rodion roman ruslan rustam savely semyon sergey sergei stanislav stepan svyatoslav
taras timofey timur tikhon valentin valery vasily viktor victor vitaly vladimir
vladislav vlad vsevolod yakov yaroslav yegor yury yuri zakhar
vanya vova dima dimon zhora kolya kostya lekha maks misha pasha petya sanya
seryoga slava stas tolya tyoma vitya vadik yura grisha borya senya romka
gosha kesha danya dan den edik
adam ahmed ali amir arsen aslan bekzat daniyar dias erlan islam karim kerim
magomed murat nurlan rakhim ramil ramazan renat sardor shohruh temur ulugbek
"""

# Мужские русские имена кириллицей
MALE_CYRILLIC = """
александр алексей альберт анатолий андрей антон аркадий артем артём арсений
богдан борис вадим валентин валерий василий виктор виталий владимир владислав
влад всеволод вячеслав геннадий георгий глеб григорий давид даниил данила
денис дмитрий евгений егор захар иван игорь илья иннокентий кирилл константин
лев леонид макар максим марк матвей михаил мирослав никита николай олег павел
петр пётр платон прохор родион роман руслан рустам савелий семен семён сергей
станислав степан святослав тарас тимофей тимур тихон федор фёдор эдуард юрий
яков ярослав
ваня вова дима димон денчик жора коля костя леха лёха макс миша паша петя
саня серега серёга слава стас толя тема тёма витя вадик юра гриша боря
андрюха андрюша сеня рома ромка гоша кеша даня данил дэн эдик
адам ахмед али амир арсен аслан бекзат данияр диас ерлан ислам карим керим
магомед мурат нурлан рахим рамиль рамазан ренат сардор шухрат темур улугбек
"""


def _words(raw: str) -> frozenset[str]:
    return frozenset(part for part in raw.split() if part)


NAMES = (
    _words(LATIN_NAMES)
    | _words(CYRILLIC_NAMES)
    | _words(CYRILLIC_SHORT)
    | _words(FEMALE_WORDS)
)
EXCEPTIONS = _words(NOT_FEMALE)

# Русскоязычный продавец: женские и мужские имена, в транслите и кириллицей
RUSSIAN_NAMES = (
    _words(LATIN_NAMES)
    | _words(CYRILLIC_NAMES)
    | _words(CYRILLIC_SHORT)
    | _words(MALE_LATIN)
    | _words(MALE_CYRILLIC)
)

# Имена короче этого по началу слова не ловим — слишком много ложных срабатываний
MIN_PREFIX = 4

# Начала слов: само имя и его основа без последней буквы — так ловятся
# уменьшительные («настюша» от «настя», «mashenka» от «masha»).
def _by_length(names) -> dict[int, set[str]]:
    table: dict[int, set[str]] = {}
    for name in names:
        if len(name) >= MIN_PREFIX:
            table.setdefault(len(name), set()).add(name)
        if len(name) >= MIN_PREFIX + 1:
            table.setdefault(len(name) - 1, set()).add(name[:-1])
    return table


_BY_LENGTH = _by_length(NAMES)
_RU_BY_LENGTH = _by_length(RUSSIAN_NAMES)

_CAMEL_RE = re.compile(r"(?<=[a-zа-яё])(?=[A-ZА-ЯЁ])")
_SPLIT_RE = re.compile(r"[^a-zа-яё]+")
_CYRILLIC_RE = re.compile(r"[а-яё]", re.IGNORECASE)


def tokens(value: str) -> list[str]:
    """Слова из ника или имени: цифры и разделители режут, CamelCase тоже."""
    if not value:
        return []
    value = _CAMEL_RE.sub(" ", str(value))
    value = value.lower().replace("ё", "е")
    return [part for part in _SPLIT_RE.split(value) if part]


def _starts_with(token: str, table: dict[int, set[str]]) -> bool:
    return any(
        token[:size] in group
        for size, group in table.items()
        if size <= len(token)
    )


# Окончания уменьшительных: «наст» + «юша», «свет» + «ка». Основа считается
# именем только с таким хвостом — иначе «Влад-им» ловилось как «Влада»
SUFFIXES = frozenset("""
а я ю е ка ька очка ечка енька онька ушка юшка юша уша юха уха ша ща ня юня
уня уля юля ся ик чик ок инка онка усик уся юся ночка нька
ka shka ushka yushka usha yusha uha yuha sha nya unya ulya yulya sya ik chik
ok inka onka ochka echka enka onka a ya
""".split())

# Основы имён от пяти букв: от них и строятся уменьшительные
_STEMS = frozenset(name[:-1] for name in NAMES if len(name) >= MIN_PREFIX + 1)


def _starts_with_name(token: str) -> bool:
    """Слово — имя целиком, имя в начале склейки, либо основа с уменьшительным.

    Просто «начинается на четыре буквы имени» брать нельзя: «Влад-им» и
    «Влад-имир» так становились Владой. Начало должно быть полным именем
    («anna» в «annamalik») или основой со знакомым хвостом («наст» + «юша»).
    """
    if token in NAMES:
        return True
    if any(token[:size] in NAMES for size in range(MIN_PREFIX, len(token))):
        return True
    return any(
        token[:size] in _STEMS and token[size:] in SUFFIXES
        for size in range(MIN_PREFIX, len(token))
    )


def has_cyrillic(value: str) -> bool:
    return bool(_CYRILLIC_RE.search(str(value or "")))


def is_russian(*values: str) -> bool:
    """Русскоязычный ли продавец: по нику, имени, фамилии и описанию профиля.

    Кириллица в любом месте — сразу да. Иначе ищем русское имя в транслите:
    «nastya_kotik» — да, «Carlusha» с текстом на португальском — нет.
    """
    for value in values:
        if has_cyrillic(value):
            return True

    for value in values:
        for token in tokens(value):
            if token in RUSSIAN_NAMES or _starts_with(token, _RU_BY_LENGTH):
                return True
    return False


MALE_NAMES = _words(MALE_LATIN) | _words(MALE_CYRILLIC) | _words(MALE_WORDS)
_MALE_BY_LENGTH = _by_length(MALE_NAMES)

# Слова, которые кончаются как женская фамилия, но фамилией не являются
NOT_SURNAME = _words("""
машина витрина картина корзина рутина причина величина середина ширина
мужчина женщина вершина глубина дубина скотина паутина равнина целина
перина пружина долина малина година льдина украина берлина рябина
любина година година мандарина витамина каротина
""")

# Женские окончания фамилий: «Иванова», «Соколова», «Донская», «Ilyina».
FEMALE_SURNAME_ENDS = (
    "ова", "ева", "ёва", "ина", "ына", "ская", "цкая", "ская", "шная",
    "ova", "eva", "ina", "yna", "skaya", "tskaya",
)
MIN_SURNAME = 6  # короче — это уже не фамилия, а «дина» или «нина»


def is_male(*values: str) -> bool:
    """Мужское имя в нике или имени профиля.

    Нужно не само по себе, а чтобы перебивать женское совпадение: «ivan_nastya»
    и «Дима и Настя» — это мужчина или магазин, в женскую тему им не надо.
    """
    for value in values:
        for token in tokens(value):
            if token in NAMES or female_surname(token):
                continue  # женское имя или женская фамилия — точно не мужчина
            if token in MALE_NAMES or _starts_with(token, _MALE_BY_LENGTH):
                return True
    return False


def female_surname(token: str) -> bool:
    """Женская фамилия по окончанию. Мужские формы («Иванов») сюда не попадают."""
    if len(token) < MIN_SURNAME or token in MALE_NAMES or token in NOT_SURNAME:
        return False
    return token.endswith(FEMALE_SURNAME_ENDS)


def is_female(*values: str, surnames: bool = False) -> bool:
    """Женский ли продавец: имя, уменьшительное, женское слово или фамилия.

    `surnames` включает разбор фамилий по окончанию. В «о себе» его включать
    нельзя: там «-ина» и «-ова» кончается половина обычных слов, и «я мужчина»
    читалось бы как женское имя.

    Мужское имя рядом всё отменяет — лучше пропустить девушку, чем прислать в
    тему мужчину: одна ошибка видна сразу, а недобор незаметен.
    """
    found = False
    for value in values:
        if any(sign in (value or "") for sign in FEMALE_EMOJI):
            found = True  # 🌸 и 👑 в имени ставят себе не мужчины
        for token in tokens(value):
            if token in EXCEPTIONS:
                continue
            if token in NAMES or _starts_with_name(token):
                found = True
            elif surnames and female_surname(token):
                found = True
    if not found:
        return False
    return not is_male(*values)
