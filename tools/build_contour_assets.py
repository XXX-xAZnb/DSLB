"""从 Hero Patterns「Topography」SVG 生成 DSLB 浅/深主题蓝色等高线瓷砖底图。

素材：Hero Patterns — Topography
作者：Steve Schoger（https://heropatterns.com/）
源文件：docs/assets/heropatterns_topography.svg（https://heropatterns.com/svg/topography.svg）
许可：Creative Commons Attribution 4.0 International（CC BY 4.0）
      https://creativecommons.org/licenses/by/4.0/
说明：CC BY 4.0 要求署名；DSLB 在 AboutDialog、CONTOUR_LICENSE.txt、docs/OPEN_SOURCE.md、
      README 与 docs/UI_ENDFIELD.md 中注明「Hero Patterns — Topography by Steve Schoger, CC BY 4.0」。
修改：用 QSvgRenderer 以 1200×1200 渲染原 600×600 无缝矢量图案，提取线条 alpha，
      分别染成浅色主题蓝 #2D5FA9（透明度 0.42）与深色夜览灰蓝 #7A94C4（透明度 0.27），
      输出 RGBA 透明底无缝瓷砖 PNG（原 600px 无缝方形，2 倍超采样更清晰）。

用法（项目目录）：
    .venv\\Scripts\\python.exe tools\\build_contour_assets.py
输出：
    src/dslb/ui/assets/contour_light.png
    src/dslb/ui/assets/contour_dark.png
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parents[1]
SRC_SVG = ROOT / "docs" / "assets" / "heropatterns_topography.svg"
OUT_DIR = ROOT / "src" / "dslb" / "ui" / "assets"
RENDER_SIZE = 1200
LIGHT_COLOR = (45, 95, 169)      # #2D5FA9
LIGHT_FACTOR = 0.42
DARK_COLOR = (122, 148, 196)     # #7A94C4 夜览灰蓝
DARK_FACTOR = 0.27


def render_alpha(svg_path: Path, size: int) -> np.ndarray:
    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
    svg = svg_path.read_text(encoding="utf-8")
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    if not renderer.isValid():
        raise RuntimeError(f"invalid SVG: {svg_path}")
    img = QImage(size, size, QImage.Format.Format_RGBA8888)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    renderer.render(p, QRectF(0, 0, size, size))
    p.end()
    img = img.convertToFormat(QImage.Format.Format_RGBA8888)
    ptr = img.constBits()
    arr = np.frombuffer(ptr, dtype=np.uint8).reshape(size, img.bytesPerLine())
    rgba = arr[:, : size * 4].reshape(size, size, 4)
    # SVG path fill #000；抗锯齿覆盖率在 alpha 通道（也兼容预乘后的 R 通道取大值）
    return np.maximum(rgba[..., 3].astype(np.float32), rgba[..., 0].astype(np.float32)) / 255.0


def build(svg_path: Path = SRC_SVG) -> None:
    alpha = np.clip(render_alpha(svg_path, RENDER_SIZE), 0.0, 1.0)
    h, w = alpha.shape
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, color, factor in (
        ("contour_light.png", LIGHT_COLOR, LIGHT_FACTOR),
        ("contour_dark.png", DARK_COLOR, DARK_FACTOR),
    ):
        rgba = np.zeros((h, w, 4), dtype=np.uint8)
        rgba[..., 0], rgba[..., 1], rgba[..., 2] = color
        rgba[..., 3] = np.clip(alpha * factor * 255.0, 0, 255).astype(np.uint8)
        Image.fromarray(rgba, "RGBA").save(OUT_DIR / name, optimize=True)
        print("wrote", OUT_DIR / name, f"opaque(alpha>10)={float((rgba[...,3] > 10).mean()):.3f}")
    print(f"source {svg_path.name}: {w}x{h} seamless tile; CC BY 4.0 Hero Patterns — Topography by Steve Schoger")


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else SRC_SVG)
