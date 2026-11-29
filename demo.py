"""Поиск по учебным регламентам. Зависимости: Python и pdftotext."""
import argparse
import math
import re
import sqlite3
import subprocess
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
NS = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
# Одна координата соответствует одной теме мини-корпуса.
TOPICS = [
    ('командиров', 'поездк', 'выезд'),
    ('расход', 'чек', 'авансов', 'бухгалтер'),
    ('vpn', 'впн', 'удалён', 'удален', 'из дома'),
    ('пропуск', 'карточк', 'бейдж'),
    ('перенос', 'перенести', 'изменения дат', 'сдвинуть'),
    ('учебн', 'сесси', 'справк'),
]


def encode(text):
    text = text.lower()
    return bytes(int(any(word in text for word in terms)) for terms in TOPICS)


def cosine(a, b):
    denominator = math.sqrt(sum(a) * sum(b))  # компоненты бинарные
    return sum(x * y for x, y in zip(a, b)) / denominator if denominator else 0.0


def sections(path):
    if path.suffix == '.pdf':
        pages = subprocess.check_output(['pdftotext', '-layout', path, '-']).decode()
        for number, page in enumerate(pages.split('\f'), 1):
            lines = [line.strip() for line in page.splitlines() if line.strip()]
            if lines:
                yield f'стр. {number}', lines[0], ' '.join(lines[1:])
    elif path.suffix == '.docx':
        with ZipFile(path) as archive:
            xml = ET.fromstring(archive.read('word/document.xml'))
        title, paragraphs = '', []
        for p in xml.findall('.//w:body/w:p', NS):
            line = ''.join(t.text or '' for t in p.findall('.//w:t', NS))
            style = p.find('w:pPr/w:pStyle', NS)
            if style is not None and style.get('{%s}val' % NS['w'], '').startswith('Heading'):
                if paragraphs:
                    yield title, title, ' '.join(paragraphs)
                title, paragraphs = line, []
            elif line:
                paragraphs.append(line)
        if paragraphs:
            yield title, title, ' '.join(paragraphs)


def build():
    db = sqlite3.connect(':memory:')
    db.create_function('cosine', 2, cosine)
    db.execute('CREATE TABLE chunks(id INTEGER PRIMARY KEY, file, location, title, body, vector BLOB)')
    db.execute('CREATE VIRTUAL TABLE words USING fts5(title, body)')
    for path in sorted((ROOT / 'docs').iterdir()):
        for location, title, body in sections(path):
            row = db.execute('INSERT INTO chunks VALUES(NULL,?,?,?,?,?)',
                             (path.name, location, title, body, encode(title + ' ' + body)))
            db.execute('INSERT INTO words(rowid,title,body) VALUES(?,?,?)', (row.lastrowid, title, body))
    return db


def search(db, question, mode='hybrid'):
    tokens = re.findall(r'[\w]+', question.lower())
    stop = {'как', 'где', 'для', 'кто', 'мне', 'что', 'из', 'на', 'в', 'по', 'за', 'к', 'и', 'с', 'о'}
    expr = ' OR '.join('"'+t+'"' for t in tokens if t not in stop)
    ranks = []
    if mode != 'vector' and expr:
        ranks.append(db.execute('SELECT rowid FROM words WHERE words MATCH ? ORDER BY rank,rowid LIMIT 5', (expr,)).fetchall())
    if mode != 'text':
        ranks.append(db.execute('SELECT id FROM chunks WHERE cosine(vector,?)>0 ORDER BY cosine(vector,?) DESC,id LIMIT 5',
                                (encode(question), encode(question))).fetchall())
    scores = {}
    for ranking in ranks:
        for rank, (key,) in enumerate(ranking, 1):
            scores[key] = scores.get(key, 0) + 1/(60+rank)
    ordered = sorted(scores, key=lambda k: (-scores[k], k))
    return [db.execute('SELECT title,body,file,location FROM chunks WHERE id=?', (k,)).fetchone() for k in ordered]


CASES = [
    ('За сколько дней согласуют командировку?', 'КМ-12'),
    ('Куда передать чеки?', 'КМ-14'),
    ('Как подключиться из дома?', 'ИТ-07'),
    ('Где заменить бейдж?', 'ИТ-09'),
    ('Как сдвинуть даты отдыха?', 'ОТ-02'),
    ('Что приложить по ОТ-05?', 'ОТ-05'),
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('question', nargs='?')
    question = parser.parse_args().question
    db = build()
    if question:
        hits = search(db, question)
        if hits:
            title, body, file, location = hits[0]
            print(body, f'[{file} | {location} | {title.split(".")[0]}]')
        else:
            print('В документах нет подтверждения.')
        return
    print('Фрагментов:', db.execute('SELECT count(*) FROM chunks').fetchone()[0])
    for mode in ['text', 'vector', 'hybrid']:
        ranks = []
        for q, expected in CASES:
            hits = search(db, q, mode)
            rank = next((i for i, row in enumerate(hits[:3], 1) if row[0].startswith(expected+'.')), 0)
            ranks.append(rank)
        print(mode, 'ranks=', ranks, 'Recall@3=%.3f MRR@3=%.3f' %
              (sum(bool(r) for r in ranks)/len(ranks), sum(1/r for r in ranks if r)/len(ranks)))
    assert not search(db, 'Стоимость парковки?')


if __name__ == '__main__':
    main()
