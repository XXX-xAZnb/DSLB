"""优化第二批（Must 1）：合并/拆分/移走文件时进度与批注随资产正确归属。"""
from __future__ import annotations

import hashlib

from dslb.core.organize import LibraryManager


def _add_item(vault, title: str, files: tuple[str, ...] = ("a.txt",), kind: str = "book"):
    catalog = vault.catalog
    item_id = catalog.create_item(kind, title)
    asset_ids = []
    for name in files:
        rel = f"library/{kind}/{item_id}/{name}"
        path = vault.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{title}-{name}", encoding="utf-8")
        asset_ids.append(
            catalog.add_asset(
                item_id, kind="text", rel_path=rel, original_name=name, format="txt",
                size=path.stat().st_size, sha256=hashlib.sha256(rel.encode()).hexdigest(),
            )
        )
    return item_id, asset_ids


def test_merge_moves_progress_and_annotations_to_host(vault):
    catalog = vault.catalog
    host, host_assets = _add_item(vault, "宿主", ("h.txt",))
    other, other_assets = _add_item(vault, "并入", ("o.txt",))
    catalog.save_progress(host, host_assets[0], position=10, total=100, percent=10)
    catalog.save_progress(other, other_assets[0], position=50, total=100, percent=50)
    ann_host = catalog.add_annotation(host, host_assets[0], "bookmark", {"label": "宿主书签"})
    ann_other = catalog.add_annotation(other, other_assets[0], "note", {"text": "并入批注"})
    ann_other_item = catalog.add_annotation(other, None, "note", {"text": "并入条目批注"})

    LibraryManager(catalog, vault.root).merge_items([host, other], "合并后", "book")

    assert catalog.get_item(other) is None
    assert catalog.get_progress(host, host_assets[0]) is not None
    moved_progress = catalog.get_progress(host, other_assets[0])
    assert moved_progress is not None and moved_progress["item_id"] == host
    anns = {a["id"]: a for a in catalog.list_annotations(host)}
    assert ann_host["id"] in anns and anns[ann_host["id"]]["asset_id"] == host_assets[0]
    assert ann_other["id"] in anns and anns[ann_other["id"]]["asset_id"] == other_assets[0]
    assert ann_other_item["id"] in anns and anns[ann_other_item["id"]]["asset_id"] is None
    assert catalog.list_annotations(other) == []


def test_split_moves_records_for_moved_assets_only(vault):
    catalog = vault.catalog
    item, assets = _add_item(vault, "拆分源", ("keep.txt", "move.txt"))
    keep_asset, move_asset = assets
    manager = LibraryManager(catalog, vault.root)
    catalog.save_progress(item, keep_asset, position=20, total=100, percent=20)
    catalog.save_progress(item, move_asset, position=60, total=100, percent=60)
    ann_keep = catalog.add_annotation(item, keep_asset, "bookmark", {"label": "保留"})
    ann_move = catalog.add_annotation(item, move_asset, "bookmark", {"label": "随文件"})
    ann_item = catalog.add_annotation(item, None, "note", {"text": "条目级"})

    new_id = manager.split_assets(item, [move_asset], "拆分后")

    assert catalog.get_progress(new_id, move_asset) is not None
    assert catalog.get_progress(item, keep_asset) is not None
    new_anns = {a["id"]: a for a in catalog.list_annotations(new_id)}
    assert ann_move["id"] in new_anns and new_anns[ann_move["id"]]["item_id"] == new_id
    old_anns = {a["id"] for a in catalog.list_annotations(item)}
    assert ann_keep["id"] in old_anns and ann_move["id"] not in old_anns
    assert ann_item["id"] in old_anns  # 条目级批注留在原条目


def test_move_partial_and_all_assets_migrates_records(vault):
    catalog = vault.catalog
    source, source_assets = _add_item(vault, "源", ("s1.txt", "s2.txt"))
    target, target_assets = _add_item(vault, "目标", ("t1.txt",))
    s1, s2 = source_assets
    manager = LibraryManager(catalog, vault.root)
    for aid, pos in ((s1, 30), (s2, 70)):
        catalog.save_progress(source, aid, position=pos, total=100, percent=pos)
    ann1 = catalog.add_annotation(source, s1, "bookmark", {"label": "s1"})
    ann2 = catalog.add_annotation(source, s2, "bookmark", {"label": "s2"})
    ann_item = catalog.add_annotation(source, None, "note", {"text": "条目级"})

    result = manager.move_assets(source, [s2], target)
    assert result["item_deleted"] is False
    assert catalog.get_progress(target, s2) is not None
    target_anns = {a["id"]: a for a in catalog.list_annotations(target)}
    assert ann2["id"] in target_anns and target_anns[ann2["id"]]["item_id"] == target
    source_anns = {a["id"]: a for a in catalog.list_annotations(source)}
    assert ann1["id"] in source_anns and ann_item["id"] in source_anns
    assert ann2["id"] not in source_anns

    result = manager.move_assets(source, [s1], target)
    assert result["item_deleted"] is True
    assert catalog.get_item(source) is None
    assert catalog.get_progress(target, s1) is not None
    all_anns = {a["id"]: a for a in catalog.list_annotations(target)}
    for ann in (ann1, ann2, ann_item):
        assert ann["id"] in all_anns and all_anns[ann["id"]]["item_id"] == target
