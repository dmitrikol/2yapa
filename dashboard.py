# -*- coding: utf-8 -*-
"""
Локальный веб-дашборд для управления парсером 2GIS.

Запуск: python dashboard.py
Открывается браузер с адресом http://127.0.0.1:8765
"""
import os
import sys
import json
import io
import threading
import contextlib
import urllib.parse
import webbrowser
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from parser_2gis_final import (
    parse_2gis, enrich_contacts, FIELD_DEFS, PRESETS, CITIES, CITY_LABELS,
    columns_for, slugify, save_csv, save_json,
)

PORT = 8765


def find_free_port(start=PORT, attempts=20):
    """Возвращает свободный порт, если 8765 занят старым сервером."""
    for p in range(start, start + attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(('127.0.0.1', p))
                return p
            except OSError:
                continue
    return start


STATE = {
    'status': 'idle',   # idle / running / done / error
    'logs': [],
    'results': [],
    'fields': [],
    'folder': '',
    'query': '',
    'error': '',
    'basename': '',
}
LOCK = threading.Lock()


class LogWriter(io.TextIOBase):
    """Перехватывает print() из парсера и складывает в лог дашборда."""
    def write(self, s):
        if s.strip():
            with LOCK:
                STATE['logs'].append(s.rstrip())
                if len(STATE['logs']) > 400:
                    del STATE['logs'][:200]
        return len(s)

    def flush(self):
        pass


def run_parse(cfg):
    """Фоновая задача парсинга."""
    with LOCK:
        STATE.update(status='running', logs=[], results=[], fields=cfg.get('fields') or ['name'],
                     folder='', query=cfg.get('query', ''), error='', basename='')
    try:
        with contextlib.redirect_stdout(LogWriter()):
            query = cfg.get('query', '').strip() or 'cafe'
            city = (cfg.get('city') or 'moscow').strip()
            max_results = int(cfg.get('max') or 100)
            fields = cfg.get('fields') or ['name']
            headless = bool(cfg.get('headless', True))
            contact_limit = int(cfg.get('contact_limit') or 0)

            print(f'Старт: {query} / {city} / до {max_results} org.')

            orgs = parse_2gis(query, city,
                              max_results=max_results, headless=headless)

            extra_fields = {'phone', 'email', 'website', 'address', 'schedule',
                            'rating', 'review_count', 'rubrics'} & set(fields)
            if extra_fields and orgs:
                count = min(contact_limit, len(orgs)) if contact_limit > 0 else len(orgs)
                print(f'\nЗагрузка данных с {count} карточек...')
                enrich_contacts(orgs, city, limit=contact_limit, headless=headless)

            folder = slugify(query)
            basename = cfg.get('out') or ('2gis_organizations_' + slugify(city))
            os.makedirs(os.path.join(BASE, folder), exist_ok=True)
            out = os.path.join(BASE, folder, basename)
            save_csv(orgs, out + '.csv', fields)
            save_json(orgs, out + '.json', fields)

            with LOCK:
                STATE['results'] = orgs
                STATE['folder'] = folder
                STATE['basename'] = basename
                STATE['status'] = 'done'
            print(f'\nГотово! {len(orgs)} организаций в папке {folder}/')
    except Exception as e:
        import traceback
        with LOCK:
            STATE['status'] = 'error'
            STATE['error'] = str(e)
            STATE['logs'].append(traceback.format_exc()[-2500:])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Не загрязняем консоль логами HTTP-запросов
        pass

    def _send(self, data, content_type='application/json', status=200, headers=None):
        if isinstance(data, (dict, list)):
            payload = json.dumps(data, ensure_ascii=False).encode('utf-8')
        elif isinstance(data, str):
            payload = data.encode('utf-8')
        else:
            payload = data
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        if headers:
            for k, v in headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ('/', '/index.html'):
            try:
                with open(os.path.join(BASE, 'dashboard.html'), 'r', encoding='utf-8') as f:
                    self._send(f.read(), 'text/html; charset=utf-8')
            except FileNotFoundError:
                self._send('dashboard.html not found', 'text/plain; charset=utf-8', 404)
            return

        if path == '/api/config':
            fields = [
                {'key': k, 'title': v[0], 'source': v[1]}
                for k, v in FIELD_DEFS.items()
            ]
            presets = [
                {'query': v[0], 'city': v[1], 'title': v[3]}
                for v in PRESETS.values()
            ]
            self._send({'fields': fields, 'presets': presets, 'cities': CITIES,
                        'city_labels': CITY_LABELS})
            return

        if path == '/api/status':
            with LOCK:
                snap = {
                    'status': STATE['status'],
                    'logs': STATE['logs'][:],
                    'folder': STATE['folder'],
                    'basename': STATE['basename'],
                    'query': STATE['query'],
                    'error': STATE['error'],
                    'count': len(STATE['results']),
                }
            self._send(snap)
            return

        if path == '/api/results':
            with LOCK:
                rows = [dict(r) for r in STATE['results']]
                fields = STATE['fields'][:]
            cols = columns_for(fields)
            self._send({
                'columns': cols,
                'rows': [{c: r.get(c, '') for c in cols} for r in rows],
            })
            return

        if path == '/api/files':
            items = []
            for entry in sorted(os.listdir(BASE)):
                full = os.path.join(BASE, entry)
                if (not os.path.isdir(full) or entry.startswith('.')
                        or entry == '__pycache__'):
                    continue
                files = []
                for fn in sorted(os.listdir(full)):
                    fpath = os.path.join(entry, fn).replace('\\', '/')
                    files.append({'name': fn, 'path': fpath,
                                  'size': os.path.getsize(os.path.join(full, fn))})
                items.append({'folder': entry, 'files': files})
            self._send(items)
            return

        if path == '/api/download':
            qs = urllib.parse.parse_qs(parsed.query)
            rel = (qs.get('path') or [''])[0].replace('/', os.sep)
            full = os.path.abspath(os.path.join(BASE, rel))
            if not full.startswith(BASE + os.sep) or not os.path.isfile(full):
                self._send('Not found', 'text/plain; charset=utf-8', 404)
                return
            with open(full, 'rb') as f:
                data = f.read()
            self._send(data, 'application/octet-stream', 200, {
                'Content-Disposition': 'attachment; filename="' + os.path.basename(full) + '"'
            })
            return

        self._send('Not found', 'text/plain; charset=utf-8', 404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)

        if parsed.path == '/api/reset':
            with LOCK:
                STATE.update(status='idle', logs=[], results=[], fields=[],
                             folder='', query='', error='', basename='')
            self._send({'ok': True})
            return

        if parsed.path != '/api/parse':
            self._send('Not found', 'text/plain; charset=utf-8', 404)
            return

        length = int(self.headers.get('Content-Length') or 0)
        try:
            cfg = json.loads(self.rfile.read(length) or b'{}')
        except Exception:
            cfg = {}

        with LOCK:
            if STATE['status'] == 'running':
                self._send({'ok': False, 'error': 'Парсинг уже запущен'}, status=409)
                return

        threading.Thread(target=run_parse, args=(cfg,), daemon=True).start()
        self._send({'ok': True})


if __name__ == '__main__':
    os.chdir(BASE)
    port = find_free_port()
    if port != PORT:
        print(f'Порт {PORT} занят, используем {port}')
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    url = f'http://127.0.0.1:{port}'
    print('=' * 60)
    print('  2GIS PARSER DASHBOARD')
    print('=' * 60)
    print(f'Откройте: {url}')
    print('Для остановки: Ctrl+C')
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nОстановлено.')
        server.server_close()
