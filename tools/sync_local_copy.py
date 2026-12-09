# -*- coding: utf-8 -*-
"""8614 多维表 → 本地 SQLite 只读副本（单向拉取）。

``backend/sync.py`` 是「子表 → 总表」的业务汇总，不是远端同步。本脚本是独立的
灾备/本地查询副本：从 8614 使用的 MySQL 源库读取业务数据，写入本地 SQLite。

方向与安全
----------
- **只读源库**：连接后执行 ``SET SESSION TRANSACTION READ ONLY`` +
  ``START TRANSACTION READ ONLY``；脚本没有任何源库写语句。
- **只写本地**：目标是一个 SQLite 文件，不碰远端。
- 默认不复制 ``kb_user`` / ``kb_perm`` / ``kb_apikey`` / ``kb_audit`` /
  ``kb_image``（账号、权限、密钥哈希、审计、图片二进制不属于“数据副本”）。

幂等
----
每张表按主键（``kb_setting`` 用 ``k``，其余用 ``id``）定位目标行，并对整行内容
做 sha256：
- 目标没有该主键 → 插入；
- 哈希相同 → 跳过；
- 哈希不同 → 更新。
重复执行不会产生重复行；``__sync_tables`` 记录每张表的 inserted/updated/skipped。

失败处理
--------
每张表一个 SQLite 事务：失败只回滚这张表并记入 ``__sync_tables.error``，其它表
继续；只要有表失败，进程退出码为 1。源库连不上退出码为 2。

调度 / 用法
-----------
手动一次（默认写到 ``backups/kb-local-copy.sqlite3``）::

    python tools/sync_local_copy.py

指定副本位置和表::

    python tools/sync_local_copy.py --dest D:/kb-local.sqlite3 \
        --tables kb_project,kb_table,kb_column,kb_row,kb_view,kb_setting

常驻每 5 分钟拉一次::

    python tools/sync_local_copy.py --interval 300

Windows 任务计划（每 10 分钟）::

    schtasks /Create /SC MINUTE /MO 10 /TN "kb-local-copy" ^
      /TR "python D:\\2611项目\\多维表格\\tools\\sync_local_copy.py --dest D:\\backups\\kb-local.sqlite3"

Linux cron::

    */10 * * * * cd /opt/tables && .venv/bin/python tools/sync_local_copy.py --dest /data/kb-local.sqlite3

源库连接沿用 ``backend/local.secrets.json`` / ``MUMA_DB_*``（与 8614 相同）。
需要指向另一套库时设置 ``MUMA_SECRETS_PATH`` 或对应环境变量。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DEFAULT_TABLES = (
    'kb_project',
    'kb_table',
    'kb_column',
    'kb_row',
    'kb_view',
    'kb_setting',
    'kb_sync',
    'kb_sync_link',
    'kb_dashboard',
    'kb_comment',
)

KEY_COLUMNS = {
    'kb_project': ('id',),
    'kb_table': ('id',),
    'kb_column': ('id',),
    'kb_row': ('id',),
    'kb_view': ('id',),
    'kb_setting': ('k',),
    'kb_sync': ('id',),
    'kb_sync_link': ('id',),
    'kb_dashboard': ('id',),
    'kb_comment': ('id',),
}

HASH_COLUMN = '__sync_hash'
SYNCED_COLUMN = '__sync_at'


# ---------------- 源库 ----------------

def open_mysql_source():
    """Connect to the source read-only and return (connection, label)."""
    import pymysql

    from backend import db as kbdb

    cfg = kbdb.config()
    source = pymysql.connect(
        host=cfg['host'],
        port=int(cfg['port']),
        user=cfg['user'],
        password=cfg['password'],
        database=cfg['database'],
        charset=cfg.get('charset') or 'utf8mb4',
        connect_timeout=int(cfg.get('connect_timeout') or 5),
        read_timeout=int(cfg.get('read_timeout') or 20),
        autocommit=False,
        cursorclass=pymysql.cursors.SSCursor,
    )
    cur = source.cursor()
    try:
        try:
            cur.execute('SET SESSION TRANSACTION READ ONLY')
        except Exception:
            # Older servers / some proxies only accept the statement form.
            cur.execute('SET TRANSACTION READ ONLY')
        cur.execute('START TRANSACTION READ ONLY')
    except Exception:
        source.close()
        raise RuntimeError('源库无法进入只读事务，已停止（不会退化成可写连接）')
    finally:
        cur.close()
    label = '%s:%s/%s' % (cfg['host'], cfg['port'], cfg['database'])
    return source, label


# ---------------- 表结构 ----------------

def _quote(name: str, source) -> str:
    if isinstance(source, sqlite3.Connection):
        return '"' + name.replace('"', '""') + '"'
    return '`' + name.replace('`', '``') + '`'


def _sqlite_type(source, type_code) -> str:
    if isinstance(source, sqlite3.Connection):
        return 'TEXT'
    import pymysql

    ft = pymysql.constants.FIELD_TYPE
    if type_code in {
        ft.TINY, ft.SHORT, ft.LONG, ft.LONGLONG, ft.INT24, ft.YEAR, ft.BIT,
    }:
        return 'INTEGER'
    if type_code in {ft.FLOAT, ft.DOUBLE, ft.DECIMAL, ft.NEWDECIMAL}:
        return 'REAL'
    if type_code in {
        ft.TINY_BLOB, ft.MEDIUM_BLOB, ft.LONG_BLOB, ft.BLOB,
    }:
        return 'BLOB'
    return 'TEXT'


def table_schema(source, table: str):
    """Return (column_names, sqlite_types) for a source table."""
    cur = source.cursor()
    try:
        cur.execute('SELECT * FROM %s LIMIT 0' % _quote(table, source))
        description = cur.description or ()
        columns = [str(item[0]) for item in description]
        types = [_sqlite_type(source, item[1]) for item in description]
    finally:
        cur.close()
    if not columns:
        raise RuntimeError('源表 %s 没有列或不存在' % table)
    if HASH_COLUMN in columns or SYNCED_COLUMN in columns:
        raise RuntimeError('源表 %s 含同步保留列名，拒绝同步' % table)
    return columns, types


def _row_hash(columns, values) -> str:
    payload = {
        column: value
        for column, value in zip(columns, values)
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _ensure_dest_table(dest: sqlite3.Connection, table: str, columns, types, keys) -> None:
    quoted = _quote(table, dest)
    col_defs = ', '.join(
        '%s %s' % (_quote(column, dest), sqlite_type)
        for column, sqlite_type in zip(columns, types)
    )
    key_sql = ', '.join(_quote(key, dest) for key in keys)
    dest.execute(
        'CREATE TABLE IF NOT EXISTS %s (%s, %s TEXT NOT NULL, %s TEXT NOT NULL, '
        'PRIMARY KEY (%s))'
        % (quoted, col_defs, HASH_COLUMN, SYNCED_COLUMN, key_sql)
    )
    existing = {
        str(row[1]) for row in dest.execute('PRAGMA table_info(%s)' % quoted).fetchall()
    }
    for column, sqlite_type in zip(columns, types):
        if column not in existing:
            dest.execute(
                'ALTER TABLE %s ADD COLUMN %s %s'
                % (quoted, _quote(column, dest), sqlite_type)
            )


def _key_values(columns, values, keys):
    index = {column: i for i, column in enumerate(columns)}
    try:
        return tuple(values[index[key]] for key in keys)
    except KeyError as exc:
        raise RuntimeError('主键列 %s 不在源表中' % exc) from None


# ---------------- 同步 ----------------

def mirror_table(source, dest: sqlite3.Connection, table: str, *,
                 batch_size: int = 1000, prune: bool = False,
                 dry_run: bool = False) -> dict:
    """Copy one table into the local SQLite mirror (idempotent by primary key)."""
    keys = KEY_COLUMNS.get(table)
    if not keys:
        raise RuntimeError('表 %s 没有定义主键列，拒绝同步' % table)
    columns, types = table_schema(source, table)
    stats = {
        'table': table, 'rows': 0, 'inserted': 0, 'updated': 0,
        'skipped': 0, 'pruned': 0, 'error': '',
    }
    if dry_run:
        cur = source.cursor()
        try:
            cur.execute('SELECT COUNT(*) FROM %s' % _quote(table, source))
            stats['rows'] = int((cur.fetchone() or (0,))[0])
        finally:
            cur.close()
        return stats

    _ensure_dest_table(dest, table, columns, types, keys)
    quoted = _quote(table, dest)
    key_sql = ' AND '.join('%s = ?' % _quote(key, dest) for key in keys)
    select_sql = 'SELECT %s FROM %s WHERE %s' % (
        HASH_COLUMN, quoted, key_sql,
    )
    insert_sql = 'INSERT INTO %s (%s) VALUES (%s)' % (
        quoted,
        ', '.join(_quote(column, dest) for column in columns)
        + ', %s, %s' % (HASH_COLUMN, SYNCED_COLUMN),
        ', '.join(['?'] * (len(columns) + 2)),
    )
    update_sql = 'UPDATE %s SET %s WHERE %s' % (
        quoted,
        ', '.join('%s = ?' % _quote(column, dest) for column in columns)
        + ', %s = ?, %s = ?' % (HASH_COLUMN, SYNCED_COLUMN),
        key_sql,
    )

    seen = set()
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    cur = source.cursor()
    try:
        cur.execute('SELECT * FROM %s' % _quote(table, source))
        while True:
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            for values in rows:
                stats['rows'] += 1
                key_values = _key_values(columns, values, keys)
                seen.add(tuple(str(v) for v in key_values))
                row_hash = _row_hash(columns, values)
                found = dest.execute(select_sql, key_values).fetchone()
                if found is None:
                    dest.execute(insert_sql, tuple(values) + (row_hash, now))
                    stats['inserted'] += 1
                elif found[0] != row_hash:
                    dest.execute(
                        update_sql, tuple(values) + (row_hash, now) + key_values
                    )
                    stats['updated'] += 1
                else:
                    stats['skipped'] += 1
    finally:
        cur.close()

    if prune:
        for (raw_key,) in dest.execute(
            'SELECT %s FROM %s' % (
                ', '.join(_quote(key, dest) for key in keys), quoted,
            )
        ).fetchall():
            if not isinstance(raw_key, tuple):
                raw_key = (raw_key,)
            if tuple(str(v) for v in raw_key) not in seen:
                dest.execute(
                    'DELETE FROM %s WHERE %s' % (quoted, key_sql), raw_key
                )
                stats['pruned'] += 1
    return stats


def sync_once(source, dest: sqlite3.Connection, tables, *,
              batch_size: int = 1000, prune: bool = False,
              dry_run: bool = False) -> dict:
    summary = {'tables': [], 'errors': 0, 'rows': 0}
    for table in tables:
        started = time.monotonic()
        try:
            dest.execute('BEGIN IMMEDIATE')
            stats = mirror_table(
                source, dest, table, batch_size=batch_size, prune=prune,
                dry_run=dry_run,
            )
            if dry_run:
                dest.execute('ROLLBACK')
            else:
                dest.execute('COMMIT')
        except Exception as exc:                  # noqa: BLE001 - one table must not stop the rest
            try:
                dest.execute('ROLLBACK')
            except sqlite3.Error:
                pass
            stats = {
                'table': table, 'rows': 0, 'inserted': 0, 'updated': 0,
                'skipped': 0, 'pruned': 0, 'error': str(exc)[:400],
            }
            summary['errors'] += 1
        stats['seconds'] = round(time.monotonic() - started, 3)
        summary['tables'].append(stats)
        summary['rows'] += int(stats.get('rows') or 0)
        if not dry_run:
            dest.execute(
                'INSERT INTO __sync_tables '
                '(table_name, rows, inserted, updated, skipped, pruned, error, synced_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(table_name) DO UPDATE SET '
                'rows=excluded.rows, inserted=excluded.inserted, updated=excluded.updated, '
                'skipped=excluded.skipped, pruned=excluded.pruned, '
                'error=excluded.error, synced_at=excluded.synced_at',
                (
                    table, stats['rows'], stats['inserted'], stats['updated'],
                    stats['skipped'], stats['pruned'], stats['error'],
                    time.strftime('%Y-%m-%d %H:%M:%S'),
                ),
            )
            dest.commit()
        print(
            '[sync] %-14s rows=%-6s ins=%-5s upd=%-5s skip=%-6s prune=%-4s %s'
            % (
                table, stats['rows'], stats['inserted'], stats['updated'],
                stats['skipped'], stats['pruned'],
                ('ERROR ' + stats['error']) if stats['error'] else '',
            ),
            flush=True,
        )
    return summary


def _open_dest(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    dest = sqlite3.connect(str(path), timeout=30)
    dest.execute('PRAGMA journal_mode=WAL')
    dest.execute('PRAGMA busy_timeout=30000')
    dest.isolation_level = None
    dest.execute(
        'CREATE TABLE IF NOT EXISTS __sync_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)'
    )
    dest.execute(
        'CREATE TABLE IF NOT EXISTS __sync_tables ('
        'table_name TEXT PRIMARY KEY, rows INTEGER NOT NULL DEFAULT 0, '
        'inserted INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL DEFAULT 0, '
        'skipped INTEGER NOT NULL DEFAULT 0, pruned INTEGER NOT NULL DEFAULT 0, '
        'error TEXT NOT NULL DEFAULT "", synced_at TEXT NOT NULL DEFAULT "")'
    )
    dest.commit()
    return dest


def _set_meta(dest: sqlite3.Connection, key: str, value: str) -> None:
    dest.execute(
        'INSERT INTO __sync_meta (key, value) VALUES (?, ?) '
        'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        (key, value),
    )
    dest.commit()


def _parse_tables(raw: str) -> list[str]:
    if not raw:
        return list(DEFAULT_TABLES)
    tables = [part.strip() for part in raw.split(',') if part.strip()]
    for table in tables:
        if table not in KEY_COLUMNS:
            raise SystemExit(
                '不支持的同步表：%s（可选：%s）'
                % (table, ', '.join(DEFAULT_TABLES))
            )
    return tables


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='8614 多维表 → 本地 SQLite 只读副本')
    parser.add_argument(
        '--dest',
        default=str(ROOT / 'backups' / 'kb-local-copy.sqlite3'),
        help='本地 SQLite 文件（默认 backups/kb-local-copy.sqlite3）',
    )
    parser.add_argument(
        '--tables', default=','.join(DEFAULT_TABLES),
        help='逗号分隔的表名；默认业务数据表（不含账号/权限/密钥/审计/图片）',
    )
    parser.add_argument('--prune', action='store_true',
                        help='删除源库已不存在的本地行（默认关闭）')
    parser.add_argument('--dry-run', action='store_true',
                        help='只统计源表行数，不写本地副本')
    parser.add_argument('--interval', type=int, default=0,
                        help='循环间隔秒数；0=只跑一次')
    parser.add_argument('--batch', type=int, default=1000,
                        help='每批读取行数（默认 1000）')
    args = parser.parse_args(argv)

    tables = _parse_tables(args.tables)
    dest_path = Path(args.dest)
    exit_code = 0
    while True:
        started = time.time()
        try:
            source, label = open_mysql_source()
        except Exception as exc:                  # noqa: BLE001
            print('[sync] 源库连接失败：%s' % exc, file=sys.stderr, flush=True)
            return 2
        try:
            dest = _open_dest(dest_path)
            try:
                _set_meta(dest, 'source', label)
                _set_meta(dest, 'last_started_at',
                          time.strftime('%Y-%m-%d %H:%M:%S'))
                summary = sync_once(
                    source, dest, tables,
                    batch_size=max(1, int(args.batch)),
                    prune=args.prune,
                    dry_run=args.dry_run,
                )
                status = 'error' if summary['errors'] else 'ok'
                _set_meta(dest, 'last_status', status)
                _set_meta(dest, 'last_finished_at',
                          time.strftime('%Y-%m-%d %H:%M:%S'))
                _set_meta(dest, 'last_duration_seconds', '%.2f' % (time.time() - started))
                print(
                    '[sync] %s in %.1fs -> %s'
                    % (status, time.time() - started, dest_path),
                    flush=True,
                )
                exit_code = 1 if summary['errors'] else 0
            finally:
                dest.close()
        finally:
            source.close()
        if args.interval <= 0:
            return exit_code
        time.sleep(max(1, args.interval))


if __name__ == '__main__':
    sys.exit(main())
