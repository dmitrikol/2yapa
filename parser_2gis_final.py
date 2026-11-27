# -*- coding: utf-8 -*-
"""
Финальный парсер данных организаций с 2GIS.

СТРАТЕГИЯ (без собственного API-ключа):
1. Playwright загружает страницу поиска и принимает «музей»
2. Перехватываем ответ API markers/clustered → 275+ маркеров
   (название, рейтинг, координаты, часы работы, атрибуты)
3. Из HTML извлекаем initialState → детальные данные (адреса)
4. Объединяем по id и сохраняем в CSV/JSON

Автор: парсер для пользователя (все ответы на русском).
"""
import json
import csv
import re
import os
import sys
from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')


def decode_js_string(s):
    """Декодирует JS string literal (содержимое JSON.parse('...'))."""
    out = []
    i = 0
    mapping = {'n': '\n', 'r': '\r', 't': '\t', 'b': '\b', 'f': '\f',
               '\\': '\\', '"': '"', "'": "'", '/': '/', '0': '\0'}
    while i < len(s):
        if s[i] == '\\' and i + 1 < len(s):
            nxt = s[i + 1]
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
            elif nxt == 'u' and i + 5 < len(s):
                try:
                    out.append(chr(int(s[i + 2:i + 6], 16)))
                    i += 6
                except ValueError:
                    out.append(s[i]); i += 1
            else:
                out.append(nxt); i += 2
        else:
            out.append(s[i]); i += 1
    return ''.join(out)


def extract_initial_state(html):
    """Извлекает Initial State приложения из HTML страницы."""
    m = re.search(r"var initialState = JSON\.parse\('(.*?)'\);", html, re.DOTALL)
    if not m:
        return {}
    try:
        return json.loads(decode_js_string(m.group(1)))
    except Exception:
        return {}


def format_schedule(schedule):
    """Форматирует часы работы в строку."""
    if not isinstance(schedule, dict):
        return ''
    days = {'Mon': 'Пн', 'Tue': 'Вт', 'Wed': 'Ср', 'Thu': 'Чт',
            'Fri': 'Пт', 'Sat': 'Сб', 'Sun': 'Вс'}
    parts = []
    for day, val in schedule.items():
        if not isinstance(val, dict):
            continue
        hours = val.get('working_hours', [])
        times = ', '.join(f"{h.get('from','')}-{h.get('to','')}" for h in hours)
        parts.append(f"{days.get(day, day)}: {times}")
    return '; '.join(parts)


CYRILLIC_MAP = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ё': 'e',
    'ж': 'zh', 'з': 'z', 'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm',
    'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u',
    'ф': 'f', 'х': 'kh', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh', 'щ': 'shch',
    'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu', 'я': 'ya',
}


def slugify(text):
    """Делает из запроса безопасное имя папки: 'Аптека' -> 'apteka'."""
    s = ''.join(CYRILLIC_MAP.get(c, c) for c in str(text).lower())
    s = re.sub(r'[^a-z0-9]+', '_', s).strip('_')
    return s or 'search'


# Доступные поля: ключ -> (название в CSV, источник данных)
FIELD_DEFS = {
    'name':       ('Название',      'основной'),
    'address':    ('Адрес',         'основной'),
    'phone':      ('Телефон',       'карточка фирмы'),
    'email':      ('Email',         'карточка фирмы'),
    'website':    ('Сайт',          'карточка фирмы'),
    'schedule':   ('Режим работы',  'основной'),
    'rating':     ('Рейтинг',       'основной'),
    'review_count': ('Отзывы',      'основной'),
    'coordinates': ('Координаты',   'основной'),
    'attributes': ('Атрибуты',      'основной'),
    'rubrics':    ('Рубрики',       'основной'),
}


def select_fields(default=('name',)):
    """
    Интерактивный выбор полей для парсинга.
    Возвращает список ключей выбранных полей.
    По умолчанию выбрано только название.
    """
    selected = set(default)
    while True:
        print('\n' + '=' * 60)
        print('  ВЫБОР ДАННЫХ ДЛЯ ПАРСИНГА')
        print('=' * 60)
        keys = list(FIELD_DEFS)
        for i, key in enumerate(keys, 1):
            title, source = FIELD_DEFS[key]
            mark = '[x]' if key in selected else '[ ]'
            print(f'  {mark} {i:2}. {title} ({source})')
        print('=' * 60)
        print("  Номер — переключить | a — все | n — только название | d — готово")
        choice = input('\nВаш выбор: ').strip().lower()
        if choice == 'd':
            if not selected:
                print('Не выбрано ни одного поля. Добавьте хотя бы название.')
                continue
            return [k for k in keys if k in selected]
        if choice == 'a':
            selected = set(keys)
            continue
        if choice == 'n':
            selected = {'name'}
            continue
        if choice.isdigit() and 1 <= int(choice) <= len(keys):
            key = keys[int(choice) - 1]
            if key in selected:
                selected.remove(key)
            else:
                selected.add(key)
            continue
        print('Неверный ввод.')


def extract_address(data):
    """Достаёт адрес из данных организации (initialState)."""
    addr = data.get('address', {}) or {}
    components = addr.get('components', []) if isinstance(addr, dict) else []
    street = ''
    number = ''
    for c in components:
        if c.get('type') == 'street_number':
            street = c.get('street', '')
            number = c.get('number', '')
    city_name = ''
    for div in data.get('adm_div', []) or []:
        if div.get('type') == 'city':
            city_name = div.get('name', '')
    parts = [city_name]
    if street:
        parts.append(f'{street}, {number}' if number else street)
    if addr.get('building_name'):
        parts.append(addr['building_name'])
    return {
        'address': ', '.join(p for p in parts if p),
        'address_comment': data.get('address_comment', ''),
    }


def extract_contacts(data):
    """Достаёт телефон, email и сайт из contact_groups страницы фирмы."""
    result = {'phone': '', 'email': '', 'website': ''}
    groups = data.get('contact_groups', []) or []
    for group in groups:
        contacts = group.get('contacts', []) if isinstance(group, dict) else []
        for c in contacts:
            if not isinstance(c, dict):
                continue
            ctype = c.get('type', '')
            value = c.get('value', '') or c.get('text', '') or ''
            if ctype == 'phone' and not result['phone']:
                result['phone'] = value
            elif ctype == 'email' and not result['email']:
                result['email'] = value
            elif ctype == 'website' and not result['website']:
                # value у website — длинная ссылка-редирект, берём text
                result['website'] = c.get('text', '') or value
    return result


def enrich_organizations(organizations, city='moscow', limit=0, headless=True):
    """
    Обогащает организации данными с их карточек на 2GIS:
    адрес, телефон, email, сайт, часы работы, рейтинг, рубрики.

    limit=0 — обработать все организации.
    initialState встроен прямо в HTML, поэтому долго ждать не нужно.
    """
    targets = [o for o in organizations if o.get('id')]
    if limit and limit > 0:
        targets = targets[:limit]
    if not targets:
        return organizations

    print(f'\nЗагружаем данные с карточек ({len(targets)} шт.)...')
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=['--disable-blink-features=AutomationControlled', '--no-sandbox'],
        )
        context = browser.new_context(
            user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            viewport={'width': 1920, 'height': 1080},
        )
        page = context.new_page()
        for i, org in enumerate(targets, 1):
            print(f'  [{i}/{len(targets)}] {org.get("name", "")[:45]}')
            try:
                url = f'https://2gis.ru/{city}/firm/{org["id"]}'
                # Предыдущая навигация sometimes ещё идёт — повторяем переход
                for attempt in range(3):
                    try:
                        page.goto(url, wait_until='domcontentloaded', timeout=45000)
                        break
                    except Exception:
                        if attempt == 2:
                            raise
                        page.wait_for_timeout(1200)
                try:
                    page.click('#acceptRiskButton', timeout=2000)
                except Exception:
                    pass
                page.wait_for_timeout(300)
                # Иногда страница ещё перезагружается — повторяем чтение
                html = ''
                for _ in range(3):
                    try:
                        html = page.content()
                        break
                    except Exception:
                        page.wait_for_timeout(1000)
                state = extract_initial_state(html)
                profile = state.get('data', {}).get('entity', {}).get('profile', {})
                wrapper = profile.get(str(org['id']), {})
                data = wrapper.get('data', {}) if isinstance(wrapper, dict) else {}
                if not isinstance(data, dict):
                    continue

                # Подтягиваем только пустые поля — уже заполненные не трогаем
                for key, value in extract_contacts(data).items():
                    if not org.get(key) and value:
                        org[key] = value
                for key, value in extract_address(data).items():
                    if not org.get(key) and value:
                        org[key] = value

                reviews = data.get('reviews', {}) or {}
                if not org.get('rating') and reviews.get('general_rating'):
                    org['rating'] = reviews['general_rating']
                if not org.get('review_count') and reviews.get('general_review_count'):
                    org['review_count'] = reviews['general_review_count']
                if not org.get('schedule') and data.get('schedule'):
                    org['schedule'] = format_schedule(data['schedule'])
                if not org.get('rubrics'):
                    rubrics = ', '.join(r.get('name', '')
                                        for r in (data.get('rubrics', []) or []))
                    if rubrics:
                        org['rubrics'] = rubrics
            except Exception as e:
                print(f'     ошибка: {str(e)[:80]}')
        browser.close()
    return organizations


# Обратная совместимость со старым именем
enrich_contacts = enrich_organizations


def parse_2gis(query, city='moscow', max_results=100, headless=False):
    """
    Основная функция парсинга.

    Args:
        query: поисковый запрос (например, 'cafe', 'ресторан')
        city: город (по умолчанию 'moscow')
        max_results: максимальное количество организаций
        headless: запускать браузер в фоновом режиме

    Returns:
        список словарей с данными организаций
    """
    markers = []
    detailed = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=['--disable-blink-features=AutomationControlled',
                  '--disable-dev-shm-usage', '--no-sandbox'],
        )
        context = browser.new_context(
            user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            viewport={'width': 1920, 'height': 1080},
        )
        page = context.new_page()
        page.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
        )

        def on_response(response):
            if 'markers/clustered' in response.url:
                try:
                    body = response.json()
                    items = body.get('result', {}).get('items', [])
                    markers.extend(items)
                except Exception:
                    pass

        page.on('response', on_response)

        url = f'https://2gis.ru/{city}/search/{query}'
        print(f'Загружаем: {url}')
        page.goto(url, wait_until='domcontentloaded', timeout=60000)
        risk_accepted = False
        try:
            page.click('#acceptRiskButton', timeout=5000)
            print('Прошли проверку 2GIS')
            risk_accepted = True
        except Exception:
            print('Проверка 2GIS не потребовалась')

        # Ждём ПОЛНЫЙ ответ markers/clustered (обычно 200+ маркеров),
        # а не первый попавшийся ответ с 1 маркером
        for _ in range(40):
            if len(markers) >= 50:
                break
            page.wait_for_timeout(1000)

        # Если маркеров мало — перезагружаем страницу и ждём ещё
        if len(markers) < 50:
            print('Маркеров мало, повторная загрузка...')
            page.reload(wait_until='domcontentloaded', timeout=60000)
            if not risk_accepted:
                try:
                    page.click('#acceptRiskButton', timeout=5000)
                except Exception:
                    pass
            for _ in range(30):
                if len(markers) >= 50:
                    break
                page.wait_for_timeout(1000)

        print(f'Перехвачено маркеров: {len(markers)}')
        html = page.content()
        browser.close()

    # Извлекаем детальные данные (адреса) из initialState
    state = extract_initial_state(html)
    profile = state.get('data', {}).get('entity', {}).get('profile', {})
    for org_id, wrapper in profile.items():
        data = wrapper.get('data', {}) if isinstance(wrapper, dict) else {}
        if not isinstance(data, dict):
            continue
        detailed[org_id] = {
            'name': data.get('name', ''),
            **extract_address(data),
            'phone': '',  # телефоны в search state отсутствуют
            'rubrics': ', '.join(r.get('name', '')
                                 for r in (data.get('rubrics', []) or [])),
        }

    # Объединяем маркеры и детальные данные
    results = []
    seen_ids = set()
    for item in markers:
        raw_id = str(item.get('id', ''))
        org_id = raw_id.split('_')[0]  # префикс = id организации
        if org_id in seen_ids:
            continue
        seen_ids.add(org_id)

        name_ex = item.get('name_ex', {})
        name = item.get('name', '') or (name_ex.get('primary', '') if isinstance(name_ex, dict) else '')
        reviews = item.get('reviews', {})
        rating = reviews.get('general_rating', '') if isinstance(reviews, dict) else ''
        review_count = reviews.get('general_review_count', '') if isinstance(reviews, dict) else ''
        stop_factors = item.get('context', {}).get('stop_factors', [])
        attributes = ', '.join(a.get('name', '') for a in stop_factors if isinstance(a, dict))

        det = detailed.get(org_id, {})
        results.append({
            'id': org_id,
            'name': det.get('name') or name,
            'address': det.get('address', ''),
            'address_comment': det.get('address_comment', ''),
            'phone': det.get('phone', ''),
            'rating': rating,
            'review_count': review_count,
            'lat': item.get('lat', ''),
            'lon': item.get('lon', ''),
            'schedule': format_schedule(item.get('schedule', {})),
            'attributes': attributes,
            'rubrics': det.get('rubrics', ''),
        })

    # Добавляем организации, которые были только в initialState
    for org_id, det in detailed.items():
        if org_id not in seen_ids:
            results.append({
                'id': org_id,
                'name': det.get('name', ''),
                'address': det.get('address', ''),
                'address_comment': det.get('address_comment', ''),
                'phone': det.get('phone', ''),
                'rating': '',
                'review_count': '',
                'lat': '', 'lon': '', 'schedule': '',
                'attributes': '', 'rubrics': det.get('rubrics', ''),
            })

    return results[:max_results]


def columns_for(fields):
    """Преобразует выбранные поля в имена колонок."""
    cols = []
    for key in fields:
        if key == 'coordinates':
            cols.extend(['lat', 'lon'])
        else:
            cols.append(key)
    return cols


def save_csv(organizations, filename='2gis_organizations.csv', fields=None):
    cols = columns_for(fields) if fields else [
        'name', 'address', 'phone', 'email', 'website', 'rating',
        'review_count', 'lat', 'lon', 'schedule', 'attributes', 'rubrics'
    ]
    # ';' — разделитель для русской версии Excel (иначе всё в первой ячейке)
    with open(filename, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=cols, delimiter=';')
        writer.writeheader()
        for org in organizations:
            writer.writerow({k: org.get(k, '') for k in cols})
    print(f'CSV сохранён: {filename}')


def save_json(organizations, filename='2gis_organizations.json', fields=None):
    if fields:
        cols = columns_for(fields)
        data = [{k: org.get(k, '') for k in cols} for org in organizations]
    else:
        data = organizations
    with open(filename, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f'JSON сохранён: {filename}')


PRESETS = {
    '1': ('cafe', 'moscow', '2gis_organizations', 'Кафе'),
    '2': ('ресторан', 'moscow', '2gis_organizations', 'Рестораны'),
    '3': ('аптека', 'moscow', '2gis_organizations', 'Аптеки'),
    '4': ('салон красоты', 'moscow', '2gis_organizations', 'Салоны красоты'),
    '5': ('АЗС', 'moscow', '2gis_organizations', 'АЗС'),
    '6': ('бар', 'moscow', '2gis_organizations', 'Бары'),
    '7': ('супермаркет', 'moscow', '2gis_organizations', 'Супермаркеты'),
    '8': ('магазин', 'moscow', '2gis_organizations', 'Магазины'),
    '9': ('банк', 'moscow', '2gis_organizations', 'Банки'),
    '10': ('банкомат', 'moscow', '2gis_organizations', 'Банкоматы'),
    '11': ('почта', 'moscow', '2gis_organizations', 'Почта'),
    '12': ('отель', 'moscow', '2gis_organizations', 'Отели'),
    '13': ('парикмахерская', 'moscow', '2gis_organizations', 'Парикмахерские'),
    '14': ('фитнес', 'moscow', '2gis_organizations', 'Фитнес-клубы'),
    '15': ('бассейн', 'moscow', '2gis_organizations', 'Бассейны'),
    '16': ('кинотеатр', 'moscow', '2gis_organizations', 'Кинотеатры'),
    '17': ('музей', 'moscow', '2gis_organizations', 'Музеи'),
    '18': ('школа', 'moscow', '2gis_organizations', 'Школы'),
    '19': ('детский сад', 'moscow', '2gis_organizations', 'Детские сады'),
    '20': ('больница', 'moscow', '2gis_organizations', 'Больницы'),
    '21': ('поликлиника', 'moscow', '2gis_organizations', 'Поликлиники'),
    '22': ('стоматология', 'moscow', '2gis_organizations', 'Стоматологии'),
    '23': ('ветеринар', 'moscow', '2gis_organizations', 'Ветеринария'),
    '24': ('автосервис', 'moscow', '2gis_organizations', 'Автосервисы'),
    '25': ('шиномонтаж', 'moscow', '2gis_organizations', 'Шиномонтаж'),
    '26': ('парковка', 'moscow', '2gis_organizations', 'Парковки'),
    '27': ('пекарня', 'moscow', '2gis_organizations', 'Пекарни'),
    '28': ('пицца', 'moscow', '2gis_organizations', 'Пиццерии'),
    '29': ('суши', 'moscow', '2gis_organizations', 'Суши-бары'),
    '30': ('торговый центр', 'moscow', '2gis_organizations', 'Торговые центры'),
}

CUSTOM_KEY = str(len(PRESETS) + 1)

CITIES = [
    'moscow', 'spb', 'kazan', 'sochi', 'ekaterinburg', 'novosibirsk',
    'samara', 'rostov-na-donu', 'ufa', 'chelyabinsk', 'krasnodar', 'vladivostok',
    'nizhny-novgorod', 'volgograd', 'perm', 'krasnoyarsk', 'voronezh', 'saratov',
    'tolyatti', 'izhevsk', 'barnaul', 'ulyanovsk', 'irkutsk', 'khabarovsk',
    'yaroslavl', 'omsk', 'orenburg', 'tomsk', 'belgorod', 'kemerovo',
    'astrakhan', 'ryazan', 'lipetsk', 'tula', 'kursk', 'penza', 'kirov',
    'cheboksary', 'kaliningrad', 'balashikha', 'khanty-mansiysk', 'surgut',
    'nizhnevartovsk', 'petrozavodsk', 'arkhangelsk', 'murmansk', 'yakutsk',
    'blagoveshchensk', 'chita', 'magnitogorsk', 'zlatoust', 'miass',
    'kamensk-uralsky', 'sterlitamak', 'novokuznetsk', 'komsomolsk-na-amure',
]

# Русские подписи городов для интерфейса. Ключи — служебные значения для URL 2GIS.
CITY_LABELS = {
    'moscow': 'Москва', 'spb': 'Санкт-Петербург', 'kazan': 'Казань',
    'sochi': 'Сочи', 'ekaterinburg': 'Екатеринбург',
    'novosibirsk': 'Новосибирск', 'samara': 'Самара',
    'rostov-na-donu': 'Ростов-на-Дону', 'ufa': 'Уфа',
    'chelyabinsk': 'Челябинск', 'krasnodar': 'Краснодар',
    'vladivostok': 'Владивосток', 'nizhny-novgorod': 'Нижний Новгород',
    'volgograd': 'Волгоград', 'perm': 'Пермь', 'krasnoyarsk': 'Красноярск',
    'voronezh': 'Воронеж', 'saratov': 'Саратов', 'tolyatti': 'Тольятти',
    'izhevsk': 'Ижевск', 'barnaul': 'Барнаул', 'ulyanovsk': 'Ульяновск',
    'irkutsk': 'Иркутск', 'khabarovsk': 'Хабаровск', 'yaroslavl': 'Ярославль',
    'omsk': 'Омск', 'orenburg': 'Оренбург', 'tomsk': 'Томск',
    'belgorod': 'Белгород', 'kemerovo': 'Кемерово', 'astrakhan': 'Астрахань',
    'ryazan': 'Рязань', 'lipetsk': 'Липецк', 'tula': 'Тула', 'kursk': 'Курск',
    'penza': 'Пенза', 'kirov': 'Киров', 'cheboksary': 'Чебоксары',
    'kaliningrad': 'Калининград', 'balashikha': 'Балашиха',
    'khanty-mansiysk': 'Ханты-Мансийск', 'surgut': 'Сургут',
    'nizhnevartovsk': 'Нижневартовск', 'petrozavodsk': 'Петрозаводск',
    'arkhangelsk': 'Архангельск', 'murmansk': 'Мурманск',
    'yakutsk': 'Якутск', 'blagoveshchensk': 'Благовещенск', 'chita': 'Чита',
    'magnitogorsk': 'Магнитогорск', 'zlatoust': 'Златоуст', 'miass': 'Миасс',
    'kamensk-uralsky': 'Каменск-Уральский', 'sterlitamak': 'Стерлитамак',
    'novokuznetsk': 'Новокузнецк', 'komsomolsk-na-amure': 'Комсомольск-на-Амуре',
}


def interactive_menu():
    """Возвращает (query, city, out, max_results) или None для выхода."""
    while True:
        print('\n' + '=' * 60)
        print('  ПАРСЕР ДАННЫХ 2GIS — что будем парсить?')
        print('=' * 60)
        for key, (_, _, _, title) in PRESETS.items():
            print(f'  {key}. {title}')
        print(f'  {CUSTOM_KEY}. Свой запрос')
        print('  0. Выход')
        print('=' * 60)
        choice = input('\nВыберите пункт (0-' + str(len(PRESETS)) + '): ').strip()

        if choice == '0':
            return None
        if choice in PRESETS:
            query, city, out, _ = PRESETS[choice]
            return query, city, out, 100
        if choice == CUSTOM_KEY:
            query = input('Введите запрос (например, "аптека"): ').strip()
            if not query:
                print('Запрос не введён, попробуйте снова.')
                continue
            print('Выберите город:')
            for i, c in enumerate(CITIES, 1):
                print(f'  {i}. {CITY_LABELS.get(c, c)}')
            city_num = input('Номер города (по умолчанию 1): ').strip()
            city = CITIES[int(city_num) - 1] if city_num and int(city_num) > 0 and int(city_num) <= len(CITIES) else CITIES[0]
            max_s = input('Сколько организаций (по умолчанию 100): ').strip()
            try:
                max_results = int(max_s) if max_s else 100
            except ValueError:
                max_results = 100
            out = '2gis_custom'
            return query, city, out, max_results
        print('Неверный выбор. Попробуйте снова.')


if __name__ == '__main__':
    import argparse
    import sys

    if len(sys.argv) > 1:
        parser = argparse.ArgumentParser(description='Парсер данных организаций 2GIS')
        parser.add_argument('query', help='поисковый запрос')
        parser.add_argument('--city', default='moscow', help='город')
        parser.add_argument('--max', type=int, default=100, help='максимум организаций')
        parser.add_argument('--headless', action='store_true', help='без окна браузера')
        parser.add_argument('--out', default='2gis_organizations', help='имя файлов')
        parser.add_argument('--fields', default='name',
                            help='поля через запятую (по умолчанию name)')
        args = parser.parse_args()
        query, city = args.query, args.city
        out, max_results = args.out, args.max
        headless = args.headless
        fields = [f.strip() for f in args.fields.split(',') if f.strip() in FIELD_DEFS]
        if not fields:
            fields = ['name']
    else:
        selected = interactive_menu()
        if selected is None:
            print('Выход.')
            raise SystemExit(0)
        query, city, out, max_results = selected
        headless = False
        fields = select_fields()

    folder = slugify(query)
    os.makedirs(folder, exist_ok=True)
    out_path = os.path.join(folder, out)

    print('\n' + '=' * 60)
    print('2YAPA')
    print(f'Запрос: {query} | Город: {city} | Максимум: {max_results}')
    print(f'Поля: ' + ', '.join(FIELD_DEFS[f][0] for f in fields))
    print(f'Папка результатов: {folder}')
    print('=' * 60)

    orgs = parse_2gis(query, city,
                      max_results=max_results, headless=headless)
    print(f'\nВсего организаций: {len(orgs)}')

    # Некоторые поля есть только на карточке фирмы — загружаем их отдельно
    extra_fields = {'phone', 'email', 'website', 'address', 'schedule',
                    'rating', 'review_count', 'rubrics'} & set(fields)
    if extra_fields and orgs:
        if len(sys.argv) > 1:
            limit = 0  # CLI: все организации
        else:
            ans = input(
                '\nДанные берутся с карточек фирм (~2 сек на каждую).\n'
                'Сколько карточек обработать? (0 — все, по умолчанию все): '
            ).strip()
            try:
                limit = int(ans) if ans else 0
            except ValueError:
                limit = 0
        enrich_contacts(orgs, city, limit=limit, headless=headless)

    for i, o in enumerate(orgs[:20], 1):
        print(f'{i}. {o["name"]}')
        if 'address' in fields and o['address']:
            print(f'   Адрес: {o["address"]} {o["address_comment"]}')
        if 'phone' in fields and o.get('phone'):
            print(f'   Телефон: {o["phone"]}')
        if 'email' in fields and o.get('email'):
            print(f'   Email: {o["email"]}')
        if 'website' in fields and o.get('website'):
            print(f'   Сайт: {o["website"]}')
        if 'rating' in fields and o['rating']:
            print(f'   Рейтинг: {o["rating"]} ({o["review_count"]} отзывов)')
        if 'coordinates' in fields and o['lat']:
            print(f'   Координаты: {o["lat"]}, {o["lon"]}')
        if 'schedule' in fields and o['schedule']:
            print(f'   Часы: {o["schedule"][:80]}')

    if orgs:
        save_csv(orgs, out_path + '.csv', fields)
        save_json(orgs, out_path + '.json', fields)
