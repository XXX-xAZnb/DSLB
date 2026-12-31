"""入库后的整理：改条目字段/分类（连带搬库内文件）、拆分资产到新条目、移除文件、删除条目。

铁律：只操作库内副本与目录记录；原始来源文件（Vault 外）永远不动。
"""
from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from pathlib import Path, PurePosixPath

from .catalog import Catalog, UNSET, generate_item_id
from .shell import unique_rel, vault_path
from .tag_presets import apply_batch_tags


class LibraryManager:
    def __init__(self, catalog: Catalog, vault_root: str | Path):
        self.catalog = catalog
        self.root = Path(vault_root).expanduser().resolve()
        self.library = self.root / "library"
        self.thumbs_dir = self.root / ".vault" / "thumbs"
        self.tmp_dir = self.root / ".vault" / "tmp"

    # ----------------------------------------------------------------- paths
    def _rel_to_path(self, rel: str) -> Path:
        # 统一的 Vault 内解析：防止被改过的库/回收站快照用 ../ 把整理操作引到库外。
        return vault_path(self.root, rel)

    def _item_dir(self, kind: str, item_id: str) -> Path:
        return self.library / kind / item_id

    def _thumb_path(self, item_id: str) -> Path:
        return self.thumbs_dir / f"{item_id}.jpg"

    def invalidate_thumbnail(self, item_id: str) -> None:
        try:
            self._thumb_path(item_id).unlink(missing_ok=True)
        except OSError:
            pass
        try:
            self.catalog.set_cover_rel(item_id, None)
        except Exception:
            pass

    # ------------------------------------------------------------ edit / move
    def update_item(
        self,
        item_id: str,
        *,
        title: str,
        kind: str,
        creator: str = "",
        description: str = "",
        tags: list[str] | None = None,
    ) -> dict:
        """保存入库后的编辑；分类变了就搬 library/<kind>/<id>/ 并同步 rel_path。"""
        item = self.catalog.get_item(item_id)
        if item is None:
            raise ValueError(f"条目不存在: {item_id}")
        if self.catalog.get_category(kind) is None:
            raise ValueError(f"未知内容分类: {kind!r}")
        title = (title or "").strip() or "未命名"
        old_kind = str(item["kind"])
        old_title = str(item["title"])
        old_creator = str(item.get("creator") or "")
        try:
            _meta = json.loads(item.get("meta_json") or "{}")
            manual_cover = isinstance(_meta, dict) and _meta.get("cover_mode") in ("manual", "scraped")
        except (TypeError, ValueError):
            manual_cover = False
        moved_from: Path | None = None
        moved_to: Path | None = None
        if old_kind != kind:
            old_dir = self._item_dir(old_kind, item_id)
            new_dir = self._item_dir(kind, item_id)
            if new_dir.exists():
                raise RuntimeError(f"目标分类目录已存在：{new_dir}")
            if old_dir.exists():
                new_dir.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(old_dir), str(new_dir))
                moved_from, moved_to = old_dir, new_dir
            try:
                self.catalog.move_item_kind(
                    item_id, old_kind, kind, title=title, creator=creator, description=description
                )
            except Exception:
                if moved_from and moved_to and moved_to.exists() and not moved_from.exists():
                    try:
                        moved_from.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(moved_to), str(moved_from))
                    except OSError:
                        pass
                raise
        else:
            self.catalog.update_item(
                item_id, title=title, creator=creator, description=description
            )
        if tags is not None:
            self.catalog.set_item_tags(item_id, tags)
        # 分类搬运后 rel_path 变了；自动封面随标题/作者/分类更新，手动封面保持
        if old_kind != kind:
            self.invalidate_thumbnail(item_id)
        elif not manual_cover and (title != old_title or creator != old_creator):
            self.invalidate_thumbnail(item_id)
        updated = self.catalog.get_item(item_id)
        assert updated is not None
        return updated

    # ----------------------------------------------------------- batch edit
    def batch_edit(
        self,
        item_ids: list[str],
        *,
        add_tags=(),
        remove_tags=(),
        category: str | None = None,
        favorite: bool | None = None,
        rating=UNSET,
    ) -> dict:
        """三态/增量批量编辑：绝不改标题、作者、简介等单条差异。

        标签为每条原标签上增/删；分类只把所选条目搬到目标分类；
        收藏/评分仅在显式指定时修改；返回实际改动与逐条错误（不因一条失败吞掉其他成功）。
        """
        ids = [str(i) for i in dict.fromkeys(item_ids or []) if str(i)]
        if category is not None and self.catalog.get_category(category) is None:
            raise ValueError(f"未知内容分类: {category!r}")
        if rating is not UNSET and rating is not None:
            if isinstance(rating, bool):
                raise ValueError("评分必须是 0–5 的数字或 None")
            try:
                num = float(rating)
            except (TypeError, ValueError) as exc:
                raise ValueError("评分必须是 0–5 的数字或 None") from exc
            if not (0.0 <= num <= 5.0):
                raise ValueError("评分超出 0–5 范围")
        errors: dict[str, str] = {}
        existing: list[tuple[str, dict]] = []
        for iid in ids:
            item = self.catalog.get_item(iid)
            if item is None:
                errors[iid] = "条目不存在"
            else:
                existing.append((iid, item))
        moved_ids: list[str] = []
        pending_meta: list[str] = []
        if category is not None:
            for iid, item in existing:
                if str(item["kind"]) == category:
                    pending_meta.append(iid)
                    continue
                dest = self._item_dir(category, iid)
                if dest.exists():
                    errors[iid] = f"目标分类目录已存在：{dest}"
                    continue
                new_tags = apply_batch_tags(
                    self.catalog.get_item_tags(iid), add_tags, remove_tags
                )
                try:
                    self.update_item(
                        iid,
                        title=str(item["title"]),
                        kind=category,
                        creator=str(item.get("creator") or ""),
                        description=str(item.get("description") or ""),
                        tags=new_tags,
                    )
                except Exception as exc:
                    errors[iid] = str(exc)
                    continue
                moved_ids.append(iid)
        else:
            pending_meta = [iid for iid, _item in existing]
        meta_result: dict = {"updated": 0, "tag_changed": [], "favorite_changed": [], "rating_changed": []}
        meta_ids = pending_meta + moved_ids
        want_meta = bool(add_tags or remove_tags or favorite is not None or rating is not UNSET)
        if meta_ids and want_meta:
            try:
                meta_result = self.catalog.batch_update_items(
                    meta_ids,
                    add_tags=add_tags,
                    remove_tags=remove_tags,
                    favorite=favorite,
                    rating=rating,
                )
            except Exception as exc:
                for iid in meta_ids:
                    errors.setdefault(iid, str(exc))
        updated_ids = list(dict.fromkeys(moved_ids + list(meta_result.get("tag_changed") or [])
                                         + list(meta_result.get("favorite_changed") or [])
                                         + list(meta_result.get("rating_changed") or [])))
        return {
            "updated": len(updated_ids),
            "updated_ids": updated_ids,
            "moved": len(moved_ids),
            "meta": meta_result,
            "errors": errors,
        }

    # ------------------------------------------------------------------ split
    def split_assets(
        self, item_id: str, asset_ids: list[int], new_title: str, *, new_kind: str | None = None
    ) -> str:
        """把条目中的部分文件拆成一个新条目（同分类、复制原标签）；原条目至少留一个文件。"""
        item = self.catalog.get_item(item_id)
        if item is None:
            raise ValueError(f"条目不存在: {item_id}")
        assets = self.catalog.list_assets(item_id)
        wanted = {int(x) for x in asset_ids}
        selected = [a for a in assets if int(a["id"]) in wanted]
        if not selected:
            raise ValueError("请选择要拆出的文件")
        if len(selected) >= len(assets):
            raise ValueError("至少保留一个文件在原条目；若要整条移走请直接改分类/标题")
        title = (new_title or "").strip()
        if not title:
            raise ValueError("请输入新条目标题")
        target_kind = new_kind or str(item["kind"])
        if self.catalog.get_category(target_kind) is None:
            raise ValueError(f"未知内容分类: {target_kind!r}")
        new_id = generate_item_id(target_kind)
        old_prefix = f"library/{item['kind']}/{item_id}/"
        self.catalog.create_item(
            target_kind,
            title,
            creator=item.get("creator", ""),
            description=item.get("description", ""),
            meta={},
            tags=self.catalog.get_item_tags(item_id),
            item_id=new_id,
        )
        used: set[str] = set()
        moved: list[tuple[Path, Path]] = []
        rel_map: dict[int, str] = {}
        try:
            for a in selected:
                rel_posix = PurePosixPath(a["rel_path"]).as_posix()
                inner = rel_posix[len(old_prefix):] if rel_posix.startswith(old_prefix) else ""
                if not inner:
                    inner = str(a["original_name"])
                dest_rel = f"library/{target_kind}/{new_id}/{unique_rel(inner, used)}"
                src = self._rel_to_path(a["rel_path"])
                dest = self._rel_to_path(dest_rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                if src.exists():
                    shutil.move(str(src), str(dest))
                moved.append((src, dest))
                rel_map[int(a["id"])] = dest_rel
            self.catalog.update_assets_owner(
                [int(a["id"]) for a in selected], new_id, rel_map, old_item_id=item_id
            )
        except Exception:
            # 回滚：文件搬回、删新条目
            for src, dest in reversed(moved):
                try:
                    if dest.exists() and not src.exists():
                        src.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(dest), str(src))
                except OSError:
                    pass
            try:
                self.catalog.delete_item(new_id)
            except Exception:
                pass
            shutil.rmtree(self._item_dir(target_kind, new_id), ignore_errors=True)
            raise
        self.invalidate_thumbnail(item_id)
        self.invalidate_thumbnail(new_id)
        return new_id

    # ----------------------------------------------------------- remove assets
    def remove_assets(self, item_id: str, asset_ids: list[int]) -> dict:
        """从条目移除所选文件（删库内副本+记录）；原件不动；若为空则整条删除。"""
        item = self.catalog.get_item(item_id)
        if item is None:
            raise ValueError(f"条目不存在: {item_id}")
        assets = self.catalog.list_assets(item_id)
        wanted = {int(x) for x in asset_ids}
        selected = [a for a in assets if int(a["id"]) in wanted]
        if not selected:
            raise ValueError("请选择要移除的文件")
        stage = self.tmp_dir / f"remove-{uuid.uuid4().hex[:10]}"
        moved: list[tuple[Path, Path]] = []
        try:
            for idx, a in enumerate(selected):
                src = self._rel_to_path(a["rel_path"])
                if src.exists():
                    dest = stage / f"{idx}-{src.name}"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dest))
                    moved.append((src, dest))
            self.catalog.remove_assets([int(a["id"]) for a in selected])
        except Exception:
            for src, dest in reversed(moved):
                try:
                    if dest.exists() and not src.exists():
                        src.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(dest), str(src))
                except OSError:
                    pass
            shutil.rmtree(stage, ignore_errors=True)
            raise
        shutil.rmtree(stage, ignore_errors=True)

        remaining = self.catalog.list_assets(item_id)
        if not remaining:
            shutil.rmtree(self._item_dir(str(item["kind"]), item_id), ignore_errors=True)
            self.catalog.delete_item(item_id)
            self.invalidate_thumbnail(item_id)
            return {"item_deleted": True, "removed": len(selected), "remaining": 0}
        self.invalidate_thumbnail(item_id)
        return {"item_deleted": False, "removed": len(selected), "remaining": len(remaining)}

    # -------------------------------------------------------- merge items
    @staticmethod
    def _rollback_moves(moved: list[tuple[Path, Path]]) -> None:
        for src, dest in reversed(moved):
            try:
                if dest.exists() and not src.exists():
                    src.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dest), str(src))
            except OSError:
                pass

    def merge_items(self, item_ids: list[str], title: str, kind: str) -> str:
        """把多个条目合并成一个作品：保留列表第一条的 ID；文件搬入其目录、标签取并集。

        可同时改标题/分类；目标分类变化时先搬保留条目的目录，其余条目的文件按需去重重命名。
        失败时回滚所有已搬文件，不改 DB。
        """
        ids: list[str] = []
        for raw in item_ids:
            sid = str(raw)
            if sid not in ids:
                ids.append(sid)
        if len(ids) < 2:
            raise ValueError("至少选择两个条目才能合并")
        if self.catalog.get_category(kind) is None:
            raise ValueError(f"未知内容分类: {kind!r}")
        title = (title or "").strip() or "未命名"
        items: list[dict] = []
        for sid in ids:
            item = self.catalog.get_item(sid)
            if item is None:
                raise ValueError(f"条目不存在: {sid}")
            items.append(item)
        host = items[0]
        host_id = str(host["id"])
        sources = items[1:]
        host_old_kind = str(host["kind"])
        host_dir = self._item_dir(host_old_kind, host_id)
        dest_dir = self._item_dir(kind, host_id)
        if host_old_kind != kind and dest_dir.exists():
            raise RuntimeError(f"目标分类目录已存在：{dest_dir}")

        used: set[str] = set()
        asset_updates: dict[int, tuple[str, str]] = {}
        host_prefix = f"library/{host_old_kind}/{host_id}/"
        for a in self.catalog.list_assets(host_id):
            rel = str(a["rel_path"])
            inner = rel[len(host_prefix):] if rel.startswith(host_prefix) else str(a["original_name"])
            used.add(inner.casefold())
            if host_old_kind != kind:
                asset_updates[int(a["id"])] = (host_id, f"library/{kind}/{host_id}/{inner}")

        host_moved = False
        moved: list[tuple[Path, Path]] = []
        try:
            if host_old_kind != kind and host_dir.exists():
                dest_dir.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(host_dir), str(dest_dir))
                host_moved = True
            for src in sources:
                src_id = str(src["id"])
                src_prefix = f"library/{src['kind']}/{src_id}/"
                for a in self.catalog.list_assets(src_id):
                    rel = str(a["rel_path"])
                    inner = rel[len(src_prefix):] if rel.startswith(src_prefix) else str(a["original_name"])
                    new_inner = unique_rel(inner, used)
                    dest_rel = f"library/{kind}/{host_id}/{new_inner}"
                    src_path = self._rel_to_path(rel)
                    dest_path = self._rel_to_path(dest_rel)
                    dest_path.parent.mkdir(parents=True, exist_ok=True)
                    if src_path.exists():
                        shutil.move(str(src_path), str(dest_path))
                        moved.append((src_path, dest_path))
                    asset_updates[int(a["id"])] = (host_id, dest_rel)

            merged_tags: list[str] = []
            for it in items:
                merged_tags.extend(self.catalog.get_item_tags(str(it["id"])))
            creator = host.get("creator") or next(
                (str(s.get("creator")) for s in sources if s.get("creator")), ""
            )
            description = host.get("description") or next(
                (str(s.get("description")) for s in sources if s.get("description")), ""
            )
            self.catalog.merge_items_into(
                host_id,
                [str(s["id"]) for s in sources],
                asset_updates,
                title=title,
                kind=kind,
                creator=creator,
                description=description,
                tags=merged_tags,
            )
        except Exception:
            self._rollback_moves(moved)
            if host_moved:
                try:
                    if dest_dir.exists() and not host_dir.exists():
                        host_dir.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(dest_dir), str(host_dir))
                except OSError:
                    pass
            raise

        for src in sources:
            sid = str(src["id"])
            self.invalidate_thumbnail(sid)
            shutil.rmtree(self._item_dir(str(src["kind"]), sid), ignore_errors=True)
        self.invalidate_thumbnail(host_id)
        return host_id

    # ----------------------------------------------------- move assets to item
    def move_assets(
        self,
        item_id: str,
        asset_ids: list[int],
        target_item_id: str,
        *,
        merge_tags: bool = False,
    ) -> dict:
        """把所选文件移入另一个已有作品（目标分类目录）；源条目清空时整条删除。"""
        if str(item_id) == str(target_item_id):
            raise ValueError("不能把文件移入原条目")
        item = self.catalog.get_item(item_id)
        target = self.catalog.get_item(target_item_id)
        if item is None:
            raise ValueError(f"源条目不存在: {item_id}")
        if target is None:
            raise ValueError(f"目标作品不存在: {target_item_id}")
        assets = self.catalog.list_assets(str(item["id"]))
        wanted = {int(x) for x in asset_ids}
        selected = [a for a in assets if int(a["id"]) in wanted]
        if not selected:
            raise ValueError("请选择要加入其他作品的文件")

        target_kind = str(target["kind"])
        target_prefix = f"library/{target_kind}/{target_item_id}/"
        used: set[str] = set()
        for a in self.catalog.list_assets(str(target_item_id)):
            rel = str(a["rel_path"])
            inner = rel[len(target_prefix):] if rel.startswith(target_prefix) else str(a["original_name"])
            used.add(inner.casefold())
        source_prefix = f"library/{item['kind']}/{item_id}/"
        moved: list[tuple[Path, Path]] = []
        rel_paths: dict[int, str] = {}
        moved_ids: list[int] = []
        try:
            for a in selected:
                rel = str(a["rel_path"])
                inner = rel[len(source_prefix):] if rel.startswith(source_prefix) else str(a["original_name"])
                new_inner = unique_rel(inner, used)
                dest_rel = f"library/{target_kind}/{target_item_id}/{new_inner}"
                src_path = self._rel_to_path(rel)
                dest_path = self._rel_to_path(dest_rel)
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                if src_path.exists():
                    shutil.move(str(src_path), str(dest_path))
                    moved.append((src_path, dest_path))
                aid = int(a["id"])
                moved_ids.append(aid)
                rel_paths[aid] = dest_rel
            delete_source = len(selected) >= len(assets)
            tags: list[str] | None = None
            if merge_tags:
                tags = self.catalog.get_item_tags(str(item["id"])) + self.catalog.get_item_tags(
                    str(target_item_id)
                )
            self.catalog.transfer_assets_to_item(
                str(item["id"]),
                str(target_item_id),
                moved_ids,
                rel_paths,
                delete_source=delete_source,
                tags=tags,
            )
        except Exception:
            self._rollback_moves(moved)
            raise

        self.invalidate_thumbnail(str(target_item_id))
        self.invalidate_thumbnail(str(item["id"]))
        if delete_source:
            shutil.rmtree(self._item_dir(str(item["kind"]), str(item["id"])), ignore_errors=True)
            return {
                "moved": len(selected),
                "item_deleted": True,
                "remaining": 0,
                "target_id": str(target_item_id),
            }
        return {
            "moved": len(selected),
            "item_deleted": False,
            "remaining": len(assets) - len(selected),
            "target_id": str(target_item_id),
        }

    # ----------------------------------------------------------- delete items
    def _trash_root(self) -> Path:
        return self.root / ".vault" / "trash"

    def delete_items(self, item_ids: list[str]) -> dict:
        """移入回收站：条目数据库快照 + 库内目录搬到 .vault/trash/<trash_id>/。

        来源原件永不动；.vault/covers 手动封面保留到清空回收站，缩略图缓存立即失效。
        """
        trashed: list[str] = []
        errors: dict[str, str] = {}
        lib_root = self.library.resolve()
        for item_id in item_ids:
            item = self.catalog.get_item(item_id)
            if item is None:
                errors[item_id] = "条目不存在"
                continue
            item_dir = self._item_dir(str(item["kind"]), item_id)
            if item_dir.exists():
                try:
                    item_dir.resolve().relative_to(lib_root)
                except Exception as exc:
                    errors[item_id] = f"删除库内文件失败：{exc}"
                    continue
            bundle = self.catalog.export_item_bundle(item_id)
            if bundle is None:
                errors[item_id] = "条目快照失败"
                continue
            trash_root = self._trash_root()
            trash_id = item_id
            suffix = 2
            while (trash_root / trash_id).exists():
                trash_id = f"{item_id}-{suffix}"
                suffix += 1
            entry_dir = trash_root / trash_id
            payload = entry_dir / "payload"
            asset_count = len(bundle.get("assets") or [])
            total_size = sum(int(a.get("size") or 0) for a in bundle.get("assets") or [])
            snapshot = {
                "version": 1,
                "trash_id": trash_id,
                "item_id": item_id,
                "title": str(item.get("title") or ""),
                "kind": str(item.get("kind") or ""),
                "trashed_at": int(time.time() * 1000),
                "asset_count": asset_count,
                "size": total_size,
                "bundle": bundle,
            }
            moved_dir = False
            try:
                entry_dir.mkdir(parents=True, exist_ok=False)
                if item_dir.exists():
                    shutil.move(str(item_dir), str(payload))
                    moved_dir = True
                tmp = entry_dir / "entry.json.part"
                tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, entry_dir / "entry.json")
            except Exception as exc:
                if moved_dir and payload.exists() and not item_dir.exists():
                    item_dir.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        shutil.move(str(payload), str(item_dir))
                    except Exception:
                        pass
                shutil.rmtree(entry_dir, ignore_errors=True)
                errors[item_id] = f"移入回收站失败：{exc}"
                continue
            try:
                self.catalog.delete_item_records(item_id)
            except Exception as exc:
                if moved_dir and payload.exists() and not item_dir.exists():
                    item_dir.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        shutil.move(str(payload), str(item_dir))
                    except Exception:
                        pass
                shutil.rmtree(entry_dir, ignore_errors=True)
                errors[item_id] = f"回收站快照回滚失败：{exc}"
                continue
            try:
                self._thumb_path(item_id).unlink(missing_ok=True)
            except OSError:
                pass
            trashed.append(trash_id)
        return {
            "deleted": trashed,  # 旧调用方兼容：已从主体库移除的 id/trash_id（首项通常同 item_id）
            "trashed": trashed,
            "errors": errors,
        }

    def list_trash(self) -> list[dict]:
        """列出回收站条目（按删除时间倒序）；损坏条目不抛出。"""
        root = self._trash_root()
        if not root.exists():
            return []
        out: list[dict] = []
        for entry in root.iterdir():
            if not entry.is_dir():
                continue
            try:
                data = json.loads((entry / "entry.json").read_text(encoding="utf-8"))
            except Exception:
                continue
            bundle = data.get("bundle") or {}
            item = bundle.get("item") or {}
            out.append({
                "trash_id": str(data.get("trash_id") or entry.name),
                "item_id": str(data.get("item_id") or item.get("id") or entry.name),
                "title": str(data.get("title") or item.get("title") or "未命名"),
                "kind": str(data.get("kind") or item.get("kind") or "docs"),
                "trashed_at": int(data.get("trashed_at") or 0),
                "asset_count": int(data.get("asset_count") or 0),
                "size": int(data.get("size") or 0),
            })
        out.sort(key=lambda r: (r["trashed_at"], r["trash_id"]), reverse=True)
        return out

    def _trash_entry(self, trash_id: str) -> tuple[Path, dict]:
        root = self._trash_root().resolve()
        entry = (root / str(trash_id)).resolve()
        if entry.parent != root or not entry.is_dir():
            raise ValueError(f"回收站条目不存在: {trash_id}")
        data = json.loads((entry / "entry.json").read_text(encoding="utf-8"))
        if not isinstance(data.get("bundle"), dict):
            raise ValueError("回收站快照损坏")
        return entry, data

    def restore_trash(self, trash_id: str) -> dict:
        """从回收站恢复单条：库内目录搬回原分类、数据库快照还原，标签/进度/评分/收藏保留。"""
        entry, data = self._trash_entry(trash_id)
        bundle = data["bundle"]
        item = bundle.get("item") or {}
        item_id = str(item.get("id") or "")
        kind = str(item.get("kind") or "docs")
        if not item_id:
            raise ValueError("回收站快照缺少条目 id")
        if self.catalog.get_item(item_id) is not None:
            raise RuntimeError(f"条目 id 已存在，无法恢复: {item_id}")
        item_dir = self._item_dir(kind, item_id)
        payload = entry / "payload"
        if item_dir.exists():
            raise RuntimeError(f"目标分类目录已存在：{item_dir}")
        moved_back = False
        try:
            if payload.exists():
                item_dir.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(payload), str(item_dir))
                moved_back = True
            if not self.catalog.restore_item_bundle(bundle):
                raise RuntimeError("恢复条目数据库记录失败（可能 id 已存在）")
        except Exception:
            if moved_back and item_dir.exists() and not payload.exists():
                try:
                    shutil.move(str(item_dir), str(payload))
                except Exception:
                    pass
            raise
        shutil.rmtree(entry, ignore_errors=True)
        try:
            self._thumb_path(item_id).unlink(missing_ok=True)
        except OSError:
            pass
        return {"restored": item_id, "kind": kind}

    def _purge_trash_entry(self, entry: Path, item_id: str) -> bool:
        """永久删除 .vault/trash 下的单个条目目录（不跟随符号链接），并清理该条目的手动封面副本与缩略图。"""
        try:
            if entry.is_symlink() or not entry.is_dir():
                return False
            shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            pass
        if entry.exists():
            return False
        covers = self.root / ".vault" / "covers"
        if item_id and covers.exists():
            for p in covers.glob(f"{item_id}.*"):
                try:
                    p.unlink()
                except OSError:
                    pass
        try:
            if item_id:
                self._thumb_path(item_id).unlink(missing_ok=True)
        except OSError:
            pass
        return True

    def prune_trash(self, retention_days: int = 0, max_size_bytes: int = 0, *, now_ms: int | None = None) -> dict:
        """按保留策略自动清理回收站（0.43.0）。

        - ``retention_days > 0``：永久删除 ``trashed_at`` 早于 now - N 天 的有效条目；
        - ``max_size_bytes > 0``：剩余条目总大小超过上限时，从最旧的开始清理直到不超限，始终保留最新 1 条；
        - 两者都 <= 0 时禁用，不删除任何内容；
        - 损坏、缺 ``trashed_at``（<=0）或含符号链接的条目不参与自动清理；
        - 只清理 ``.vault/trash`` 下的库内副本与其手动封面/缩略图，原始来源文件不动。
        返回 ``expired`` / ``overflow`` / ``removed``（trash_id 列表）、``count``、``freed_bytes``、``remaining``。
        """
        try:
            days = max(0, int(retention_days))
        except (TypeError, ValueError):
            days = 0
        try:
            quota = max(0, int(max_size_bytes))
        except (TypeError, ValueError):
            quota = 0
        root = self._trash_root()
        result = {"expired": [], "overflow": [], "removed": [], "count": 0, "freed_bytes": 0, "remaining": 0}
        if not root.exists():
            return result
        if days <= 0 and quota <= 0:
            result["remaining"] = len(self.list_trash())
            return result
        now = int(time.time() * 1000) if now_ms is None else int(now_ms)
        records: list[dict] = []
        for entry in root.iterdir():
            if entry.is_symlink() or not entry.is_dir():
                continue
            try:
                data = json.loads((entry / "entry.json").read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict) or not isinstance(data.get("bundle"), dict):
                continue
            try:
                trashed_at = int(data.get("trashed_at") or 0)
                size = max(0, int(data.get("size") or 0))
            except (TypeError, ValueError):
                continue
            if trashed_at <= 0:
                continue
            records.append({
                "name": entry.name,
                "entry": entry,
                "trash_id": str(data.get("trash_id") or entry.name),
                "item_id": str(data.get("item_id") or ""),
                "trashed_at": trashed_at,
                "size": size,
            })
        expired_names: set[str] = set()
        if days > 0:
            cutoff = now - days * 86400 * 1000
            for rec in records:
                if rec["trashed_at"] < cutoff:
                    expired_names.add(rec["name"])
        kept = [rec for rec in records if rec["name"] not in expired_names]
        overflow_names: set[str] = set()
        if quota > 0 and kept:
            kept.sort(key=lambda rec: (rec["trashed_at"], rec["trash_id"], rec["name"]))
            total = sum(rec["size"] for rec in kept)
            # 始终保留最新 1 条（即使它自身超过上限，也不会在删除后的下一次清理中立刻消失）
            while total > quota and len(kept) > 1:
                rec = kept.pop(0)
                overflow_names.add(rec["name"])
                total -= rec["size"]
        expired: list[str] = []
        overflow: list[str] = []
        removed: list[str] = []
        freed = 0
        for rec in records:
            if rec["name"] not in expired_names and rec["name"] not in overflow_names:
                continue
            if not self._purge_trash_entry(rec["entry"], rec["item_id"]):
                continue
            removed.append(rec["trash_id"])
            freed += rec["size"]
            if rec["name"] in expired_names:
                expired.append(rec["trash_id"])
            else:
                overflow.append(rec["trash_id"])
        result.update({
            "expired": expired, "overflow": overflow, "removed": removed,
            "count": len(removed), "freed_bytes": freed, "remaining": len(self.list_trash()),
        })
        return result

    def empty_trash(self) -> int:
        """永久清空回收站（含手动封面副本）；返回清除条目数。"""
        root = self._trash_root()
        if not root.exists():
            return 0
        count = 0
        for entry in list(root.iterdir()):
            if entry.is_symlink() or not entry.is_dir():
                continue
            item_id = ""
            try:
                data = json.loads((entry / "entry.json").read_text(encoding="utf-8"))
                item_id = str(data.get("item_id") or "")
            except Exception:
                pass
            self._purge_trash_entry(entry, item_id)
            count += 1
        return count
