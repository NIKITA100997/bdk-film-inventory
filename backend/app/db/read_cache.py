from sqlalchemy.orm import Session


def read_cache(db: Session, name: str) -> dict | None:
    """Кэш на время одного ЧИТАЮЩЕГО запроса (16.10: список заданий цеха
    делал ~28 тыс. запросов к базе — остаток одного рулона, аналоги ширин и
    «Ламис» считались заново для каждой строки). Включается только в
    списках (begin_read_cache), в запросах, которые пишут, — None."""
    store = db.info.get("read_cache")
    return None if store is None else store.setdefault(name, {})


def begin_read_cache(db: Session) -> None:
    db.info["read_cache"] = {}


def read_cached_map(db: Session, name: str, ids: list[int], loader, default):
    """Кэшировать пакетные агрегаты между сериализацией нескольких задач."""
    cache = read_cache(db, name)
    if cache is None:
        return loader(ids)
    missing = list(dict.fromkeys(value for value in ids if value not in cache))
    if missing:
        cache.update(loader(missing))
        for value in missing:
            cache.setdefault(value, default() if callable(default) else default)
    return {value: cache[value] for value in ids}
