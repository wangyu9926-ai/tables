# -*- coding: utf-8 -*-
"""本地副本同步回归（SQLite 源/目标，不需要 MySQL）。"""
import sqlite3
import sys
import tempfile
import types
from pathlib import Path

import pytest

from tools import sync_local_copy as sync


def _source():
    src = sqlite3.connect(':memory:')
    src.execute(
        'CREATE TABLE kb_project ('
        'id INTEGER PRIMARY KEY, name TEXT NOT NULL, icon TEXT, sort INTEGER, deleted INTEGER)'
    )
    src.execute(
        'CREATE TABLE kb_setting (k TEXT PRIMARY KEY, v TEXT NOT NULL)'
    )
    src.executemany(
        'INSERT INTO kb_project (id, name, icon, sort, deleted) VALUES (?, ?, ?, ?, ?)',
        [
            (1, '项目A', '📁', 1, 0),
            (2, '项目B', '📁', 2, 1),
        ],
    )
    src.executemany(
        'INSERT INTO kb_setting (k, v) VALUES (?, ?)',
        [('tblfilter:1', '{"a":1}'), ('replica:2', '{"master_tid":1}')],
    )
    src.commit()
    return src


def _dest(tmp_path):
    return sync._open_dest(tmp_path / 'copy.sqlite3')


def test_first_sync_inserts_and_second_sync_is_idempotent(tmp_path):
    src = _source()
    dest = _dest(tmp_path)
    try:
        first = sync.sync_once(src, dest, ['kb_project', 'kb_setting'])
        assert first['errors'] == 0
        by_table = {item['table']: item for item in first['tables']}
        assert by_table['kb_project']['inserted'] == 2
        assert by_table['kb_setting']['inserted'] == 2
        assert dest.execute('SELECT COUNT(*) FROM kb_project').fetchone()[0] == 2

        second = sync.sync_once(src, dest, ['kb_project', 'kb_setting'])
        by_table = {item['table']: item for item in second['tables']}
        assert by_table['kb_project']['inserted'] == 0
        assert by_table['kb_project']['updated'] == 0
        assert by_table['kb_project']['skipped'] == 2
        assert by_table['kb_setting']['skipped'] == 2
    finally:
        dest.close()
        src.close()


def test_changed_row_updates_and_new_row_inserts(tmp_path):
    src = _source()
    dest = _dest(tmp_path)
    try:
        sync.sync_once(src, dest, ['kb_project'])
        src.execute("UPDATE kb_project SET name='项目A改' WHERE id=1")
        src.execute("INSERT INTO kb_project (id, name, icon, sort, deleted) VALUES (3, '项目C', '📁', 3, 0)")
        src.commit()

        result = sync.sync_once(src, dest, ['kb_project'])
        stats = result['tables'][0]
        assert stats['updated'] == 1
        assert stats['inserted'] == 1
        assert stats['skipped'] == 1
        assert dest.execute('SELECT name FROM kb_project WHERE id=1').fetchone()[0] == '项目A改'
    finally:
        dest.close()
        src.close()


def test_prune_is_opt_in(tmp_path):
    src = _source()
    dest = _dest(tmp_path)
    try:
        sync.sync_once(src, dest, ['kb_project'])
        src.execute('DELETE FROM kb_project WHERE id=2')
        src.commit()

        keep = sync.sync_once(src, dest, ['kb_project'])
        assert keep['tables'][0]['pruned'] == 0
        assert dest.execute('SELECT COUNT(*) FROM kb_project').fetchone()[0] == 2

        pruned = sync.sync_once(src, dest, ['kb_project'], prune=True)
        assert pruned['tables'][0]['pruned'] == 1
        assert dest.execute('SELECT COUNT(*) FROM kb_project').fetchone()[0] == 1
    finally:
        dest.close()
        src.close()


def test_one_missing_table_does_not_stop_the_others(tmp_path):
    src = _source()
    dest = _dest(tmp_path)
    try:
        result = sync.sync_once(src, dest, ['kb_project', 'kb_missing'])
        by_table = {item['table']: item for item in result['tables']}
        assert result['errors'] == 1
        assert by_table['kb_project']['error'] == ''
        assert by_table['kb_project']['inserted'] == 2
        assert 'kb_missing' in by_table['kb_missing']['error']
        # The failed table must not leave a half-created destination table.
        names = {
            row[0]
            for row in dest.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert 'kb_missing' not in names
    finally:
        dest.close()
        src.close()


def test_dry_run_does_not_create_data_tables(tmp_path):
    src = _source()
    dest = _dest(tmp_path)
    try:
        result = sync.sync_once(src, dest, ['kb_project'], dry_run=True)
        assert result['tables'][0]['rows'] == 2
        names = {
            row[0]
            for row in dest.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert 'kb_project' not in names
    finally:
        dest.close()
        src.close()


def test_primary_key_is_required():
    with pytest.raises(RuntimeError):
        sync.mirror_table(None, None, 'kb_idem')


def test_open_mysql_source_starts_a_read_only_transaction(monkeypatch):
    executed = []
    closed = {'source': False}

    class FakeCursor:
        def execute(self, sql, *args):
            executed.append(str(sql))

        def close(self):
            pass

    class FakeSource:
        def cursor(self):
            return FakeCursor()

        def close(self):
            closed['source'] = True

    fake_pymysql = types.SimpleNamespace(
        connect=lambda **kwargs: FakeSource(),
        cursors=types.SimpleNamespace(SSCursor=object),
    )
    monkeypatch.setitem(sys.modules, 'pymysql', fake_pymysql)
    from backend import db as kbdb
    monkeypatch.setattr(
        kbdb,
        'config',
        lambda: {
            'host': 'db.example', 'port': 3306, 'user': 'u',
            'password': 'p', 'database': 'd', 'charset': 'utf8mb4',
            'connect_timeout': 5, 'read_timeout': 20,
        },
    )

    source, label = sync.open_mysql_source()
    assert label == 'db.example:3306/d'
    assert any('READ ONLY' in sql for sql in executed)
    assert any(sql.startswith('START TRANSACTION READ ONLY') for sql in executed)
    assert closed['source'] is False
