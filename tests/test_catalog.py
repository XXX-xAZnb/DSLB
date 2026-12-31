from dslb.core.catalog import Catalog


def test_search_and_filters(vault):
    c = vault.catalog
    a = c.create_item("anime", "葬送的芙莉莲", creator="山田钟人", tags="奇幻,冒险")
    c.create_item("book", "三体", creator="刘慈欣")
    c.create_item("music", "周杰伦精选", creator="周杰伦")
    d = c.create_item("docs", "Python 手册", description="本地内容库设计文档")

    # FTS5 trigram：>=3 字命中
    assert [r["id"] for r in c.list_items(query="芙莉莲")] == [a]
    # <3 字回退 LIKE
    assert [r["title"] for r in c.list_items(query="三")] == ["三体"]
    assert [r["title"] for r in c.list_items(query="莉莲")] == ["葬送的芙莉莲"]
    # 英文大小写不敏感、描述命中
    assert [r["id"] for r in c.list_items(query="python")] == [d]
    assert [r["id"] for r in c.list_items(query="本地内容库")] == [d]
    # 作者命中
    assert [r["title"] for r in c.list_items(query="刘慈欣")] == ["三体"]
    # 类型过滤
    assert c.list_items(kind="music")[0]["title"] == "周杰伦精选"
    assert c.list_items(kind="docs", query="周杰伦") == []
    # 特殊字符不炸
    c.list_items(query='"()*:^')
    assert c.list_items(query="不存在的内容") == []
    # 计数
    counts = c.counts_by_kind()
    assert counts["all"] == 4 and counts["anime"] == 1 and counts["manga"] == 0 and counts["docs"] == 1


def test_stats_and_asset_counts(vault, make_file):
    from dslb.core.importer import ImportService

    svc = ImportService(vault.catalog, vault.root)
    svc.import_paths([make_file("a.txt", "one")])
    svc.import_paths([make_file("b.mkv", "two")])
    items = vault.catalog.list_items()
    assert {i["title"] for i in items} == {"a", "b"}
    b = next(i for i in items if i["title"] == "b")
    assert b["kind"] == "movie" and b["asset_count"] == 1 and b["total_size"] == 3
    stats = vault.catalog.stats()
    assert stats["items"] == 2 and stats["assets"] == 2 and stats["bytes"] == 6
