"""Копия базы перед подъёмом схемы и отказ открыть базу (решение 0076 п. 6).

Владелец счёта заменяет файлы программы новой версией и открывает старую
базу. Каждая проверка начинается с того, что сломается и что он увидит.
"""

from __future__ import annotations

import pathlib
import sqlite3

import pytest

from market import storage
from market.journal import DecisionRecord, RunOrigin, SessionRecord
from market.storage import SCHEMA_VERSION, CandleStore, StoreRefused, backups_of
from tests.market_helpers import msk

AT = msk(2026, 12, 24, 10, 0)
OLDER = SCHEMA_VERSION - 1


def _stamp(path: pathlib.Path, version: int) -> None:
    raw = sqlite3.connect(path)
    raw.execute(f"PRAGMA user_version = {version}")
    raw.commit()
    raw.close()


def _read(path: pathlib.Path, sql: str) -> object:
    raw = sqlite3.connect(path)
    try:
        ((value,),) = raw.execute(sql).fetchall()
    finally:
        raw.close()
    return value


def _older_database(path: pathlib.Path) -> None:
    """База прошлой схемы с боевым прогоном и строкой журнала решений."""
    with CandleStore(path) as store:
        session = store.open_journal_session(SessionRecord(RunOrigin.LIVE), now=AT)
        store.write_decision(session.id, DecisionRecord(AT, "вход", "проба"))
    _stamp(path, OLDER)


def test_an_upgrade_leaves_a_copy_of_the_old_database_beside_it(tmp_path: pathlib.Path) -> None:
    """Перед подъёмом схемы рядом с базой ложится её копия, снятая до подъёма.

    Сломается: копия перед подъёмом схемы не снимается → после неудачной
    миграции человеку нечего вернуть, журналы сделок потеряны.
    """
    path = tmp_path / "candles.sqlite3"
    _older_database(path)

    with CandleStore(path) as store:
        made = store.backup

    assert made is not None, "схема поднята без копии"
    assert backups_of(path) == (made,)
    assert made.parent == path.parent and made.name.isascii(), made
    assert _read(made, "PRAGMA user_version") == OLDER, "копия снята не до подъёма"
    assert _read(made, "SELECT COUNT(*) FROM journal_decision") == 1, "в копии нет журнала"
    assert _read(path, "PRAGMA user_version") == SCHEMA_VERSION


def test_no_copy_is_taken_without_an_upgrade(tmp_path: pathlib.Path) -> None:
    """Без подъёма схемы копии нет — ни на свежей базе, ни на повторном открытии.

    Сломается: копия снимается на каждом открытии или на свежей базе →
    через два перезапуска копию до обновления вытесняют копии текущей схемы,
    и вернуть становится нечего.
    """
    path = tmp_path / "candles.sqlite3"
    with CandleStore(path) as fresh:
        assert fresh.backup is None, "копия свежей пустой базы"
    assert backups_of(path) == ()

    _older_database(path)
    with CandleStore(path) as store:
        made = store.backup
    for _ in range(2):
        with CandleStore(path) as again:
            assert again.backup is None, "копия снята без подъёма схемы"
    assert backups_of(path) == (made,)


def test_two_newest_copies_are_kept_and_foreign_files_are_left_alone(
    tmp_path: pathlib.Path,
) -> None:
    """Рядом с базой остаются две новейшие копии; чужие файлы не трогаются.

    Сломается: чистка удаляет новую копию вместо старой → вернуть можно
    только самую старую, с журналами многомесячной давности.

    Сломается: чистка задевает чужой файл → удалена копия, которую человек
    сделал сам и назвал по-своему.
    """
    path = tmp_path / "candles.sqlite3"
    _older_database(path)
    oldest = tmp_path / "candles.backup-v5-20260101-100000.sqlite3"
    previous = tmp_path / "candles.backup-v6-20260601-100000.sqlite3"
    own = (tmp_path / "candles.backup-mine.sqlite3", tmp_path / "candles-copy.sqlite3")
    for file in (oldest, previous, *own):
        file.write_bytes(b"copy")

    with CandleStore(path) as store:
        made = store.backup

    assert made is not None
    assert backups_of(path) == (made, previous)
    assert not oldest.exists(), "лишняя старая копия осталась"
    assert all(file.exists() for file in own), "чистка копий удалила чужой файл"


def test_a_failed_copy_stops_the_upgrade(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Копия не легла — схема не поднимается, база не тронута.

    Сломается: копия не легла, а миграция пошла → после неудачной миграции
    человеку нечего вернуть. Прежние данные важнее новой схемы.
    """
    path = tmp_path / "candles.sqlite3"
    _older_database(path)
    nowhere = tmp_path / "no-such-folder"
    monkeypatch.setattr(
        storage, "_backup_target", lambda db, version, moment: nowhere / "copy.sqlite3"
    )

    with pytest.raises(StoreRefused) as refused:
        CandleStore(path)

    assert _read(path, "PRAGMA user_version") == OLDER, "миграция прошла без копии"
    assert _read(path, "SELECT COUNT(*) FROM journal_decision") == 1
    assert str(path) in str(refused.value), "отказ не называет файл базы"
    assert not nowhere.exists()


def test_a_newer_database_is_refused_with_a_copy_this_version_can_read(
    tmp_path: pathlib.Path,
) -> None:
    """Отказ «база новее» называет копию, которую эта версия прочтёт.

    Сломается: отказ «база от более новой версии» не называет копию →
    человек не знает, что вернуть, и удаляет базу вместе с журналами.
    Назвать копию новее программы — отправить его в тот же отказ по кругу.
    """
    path = tmp_path / "candles.sqlite3"
    with CandleStore(path):
        pass
    _stamp(path, SCHEMA_VERSION + 2)
    readable = tmp_path / f"candles.backup-v{SCHEMA_VERSION}-20261201-100000.sqlite3"
    too_new = tmp_path / f"candles.backup-v{SCHEMA_VERSION + 1}-20261220-100000.sqlite3"
    for file in (readable, too_new):
        file.write_bytes(b"copy")

    with pytest.raises(StoreRefused, match="более новой версией") as refused:
        CandleStore(path)

    text = str(refused.value)
    assert readable.name in text, f"копия, которую можно вернуть, не названа: {text}"
    assert too_new.name not in text, f"названа копия, которую эта версия не откроет: {text}"
    assert _read(path, "PRAGMA user_version") == SCHEMA_VERSION + 2
