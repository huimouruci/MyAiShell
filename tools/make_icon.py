"""生成应用图标（assets/myaishell.ico）。开发期一次性脚本。

源图：assets/avatar.png（机器人猫，不透明、深炭灰背景）。
做法：
  1. 从四边做「背景色」洪水填充，把与背景连通的像素抠成透明；
  2. 裁到主体包围盒（尽量填满画布，提升小尺寸可读性）；
  3. 给主体加一圈深炭灰描边，使浅灰猫在浅色/深色任务栏都能看清；
  4. 按 16/20/24/32/40/48/64/96/128/256 多尺寸渲染成带 alpha 的 ICO（标准 BMP/BGRA 条目，Windows 任务栏兼容性最佳）。
同时导出 assets/logo.png 供界面复用。
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "assets" / "avatar.png"
ICO = ROOT / "assets" / "myaishell.ico"
PNG = ROOT / "assets" / "logo.png"
SIZES = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
BG_THRESHOLD = 90           # 亮度阈值（L=0.299R+0.587G+0.114B）；猫浅灰(~190)/阴影片区(~125) 高于此值，深炭灰背景(~40) 低于此值
OUTLINE_COLOR = (0x1B, 0x23, 0x30)   # 描边色 #1b2330（深炭灰，B,G,R）
PAD_RATIO = 0.05            # 画布留白比例（越小主体越大）


def detect_bg(img: QImage):
    w, h = img.width(), img.height()
    pts = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1),
           (w // 2, 0), (w // 2, h - 1), (0, h // 2), (w - 1, h // 2)]
    cols = [img.pixelColor(x, y).getRgb()[:3] for x, y in pts]
    n = len(cols)
    return (sum(c[0] for c in cols) // n,
            sum(c[1] for c in cols) // n,
            sum(c[2] for c in cols) // n)


def _buffer(img: QImage):
    ba = bytearray(img.bits())
    return ba, img.bytesPerLine()


def remove_bg(img: QImage, thr: int = BG_THRESHOLD):
    """从四边做背景色洪水填充，把与背景连通的像素抠成透明；主体阴影片区不会被误删。"""
    img = img.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    ba, bpl = _buffer(img)
    bg = detect_bg(img)
    thr2 = thr * thr

    def is_bg(x, y):
        i = y * bpl + x * 4
        if ba[i + 3] < 10:
            return True
        r, g, b = ba[i + 2], ba[i + 1], ba[i]
        dr, dg, db = r - bg[0], g - bg[1], b - bg[2]
        return dr * dr + dg * dg + db * db <= thr2

    idx = lambda x, y: y * w + x
    bgmask = bytearray(w * h)
    stack = []
    for x in range(w):
        for y in (0, h - 1):
            if not bgmask[idx(x, y)] and is_bg(x, y):
                bgmask[idx(x, y)] = 1
                stack.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            if not bgmask[idx(x, y)] and is_bg(x, y):
                bgmask[idx(x, y)] = 1
                stack.append((x, y))
    while stack:
        x, y = stack.pop()
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if 0 <= nx < w and 0 <= ny < h and not bgmask[idx(nx, ny)] and is_bg(nx, ny):
                bgmask[idx(nx, ny)] = 1
                stack.append((nx, ny))
    for y in range(h):
        for x in range(w):
            if bgmask[idx(x, y)]:
                ba[y * bpl + x * 4 + 3] = 0
    img.bits()[:] = ba
    return img


def smooth_mask(img: QImage, radius: int = 2, thr: int = 128):
    """对不透明掩膜做「盒式模糊 + 阈值」平滑（经典选区羽化反推），消除洪水填充在柔和阴影边界产生的锯齿/毛刺，

    同时保留耳朵等实心结构。仅改动 alpha。
    """
    img = img.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    ba, bpl = _buffer(img)
    idx = lambda x, y: y * w + x
    f = [1.0 if ba[y * bpl + x * 4 + 3] > 10 else 0.0
         for y in range(h) for x in range(w)]
    k = 2 * radius + 1
    tmp = [0.0] * (w * h)
    for y in range(h):
        s = 0.0
        for x in range(-radius, radius + 1):
            xx = min(max(x, 0), w - 1)
            s += f[idx(xx, y)]
        tmp[idx(0, y)] = s / k
        for x in range(1, w):
            add_x = min(x + radius, w - 1)
            sub_x = max(x - radius - 1, 0)
            s += f[idx(add_x, y)] - f[idx(sub_x, y)]
            tmp[idx(x, y)] = s / k
    out = [0.0] * (w * h)
    for x in range(w):
        s = 0.0
        for y in range(-radius, radius + 1):
            yy = min(max(y, 0), h - 1)
            s += tmp[idx(x, yy)]
        out[idx(x, 0)] = s / k
        for y in range(1, h):
            add_y = min(y + radius, h - 1)
            sub_y = max(y - radius - 1, 0)
            s += tmp[idx(x, add_y)] - tmp[idx(x, sub_y)]
            out[idx(x, y)] = s / k
    t = thr / 255.0
    for y in range(h):
        for x in range(w):
            ba[y * bpl + x * 4 + 3] = 255 if out[idx(x, y)] >= t else 0
    img.bits()[:] = ba
    return img


def remove_green(img: QImage):
    """去除颈部绿色电路点：绿色（高 G、低 R/B）与青色眼睛（高 B）区分，仅删绿色点，不动青色眼睛。"""
    img = img.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    ba, bpl = _buffer(img)
    for y in range(h):
        for x in range(w):
            i = y * bpl + x * 4
            if ba[i + 3] < 10:
                continue
            r, g, b = ba[i + 2], ba[i + 1], ba[i]
            if g > 110 and (g - r) > 50 and (g - b) > 50:
                ba[i + 3] = 0
    img.bits()[:] = ba
    return img


def remove_residual_bg(img: QImage, thr: int = 65):
    """清理仍残留、颜色接近背景的散点/抗锯齿残边（绝不动浅灰主体）。阈值仅比背景略宽。"""
    img = img.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    ba, bpl = _buffer(img)
    bg = detect_bg(img)
    thr2 = thr * thr
    for y in range(h):
        for x in range(w):
            i = y * bpl + x * 4
            if ba[i + 3] < 10:
                continue
            r, g, b = ba[i + 2], ba[i + 1], ba[i]
            dr, dg, db = r - bg[0], g - bg[1], b - bg[2]
            if dr * dr + dg * dg + db * db <= thr2:
                ba[i + 3] = 0
    img.bits()[:] = ba
    return img


def tight_crop(img: QImage):
    """裁到不透明像素的包围盒。"""
    w, h = img.width(), img.height()
    ba, bpl = _buffer(img)
    minx, miny, maxx, maxy = w, h, -1, -1
    for y in range(h):
        for x in range(w):
            if ba[y * bpl + x * 4 + 3] > 10:
                minx = min(minx, x); maxx = max(maxx, x)
                miny = min(miny, y); maxy = max(maxy, y)
    if maxx < 0:
        return img
    return img.copy(minx, miny, maxx - minx + 1, maxy - miny + 1)


def tint(img: QImage, rgb):
    """把可见像素染成指定颜色（B,G,R），保留 alpha。"""
    out = img.copy()
    ba, bpl = _buffer(out)
    w, h = out.width(), out.height()
    bb, gg, rr = rgb
    for y in range(h):
        for x in range(w):
            i = y * bpl + x * 4
            if ba[i + 3] > 10:
                ba[i], ba[i + 1], ba[i + 2] = bb, gg, rr
    out.bits()[:] = ba
    return out


def render(cat: QImage, size: int):
    cw, ch = cat.width(), cat.height()
    pad = max(1, int(size * PAD_RATIO))
    avail = size - 2 * pad
    scale = min(avail / cw, avail / ch)
    tw, th = max(1, int(cw * scale)), max(1, int(ch * scale))
    scaled = cat.scaled(tw, th, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    dark = tint(cat, OUTLINE_COLOR).scaled(tw, th, Qt.KeepAspectRatio, Qt.SmoothTransformation)

    canvas = QImage(size, size, QImage.Format_ARGB32)
    canvas.fill(0)
    p = QPainter(canvas)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    ox, oy = (size - tw) // 2, (size - th) // 2
    ow = max(1, round(size / 40))          # 描边宽度随尺寸缩放
    for dx in (-ow, 0, ow):
        for dy in (-ow, 0, ow):
            if dx == 0 and dy == 0:
                continue
            p.drawImage(ox + dx, oy + dy, dark)
    p.drawImage(ox, oy, scaled)
    p.end()
    return canvas


def _bmp_entry(qimg: QImage) -> bytes:
    """把一张 ARGB32 方图转成 ICO 用的 BMP（BGRA / 32 位 / 无损 / 自下而上）条目体。

    返回：BITMAPINFOHEADER(40) + XOR(BGRA, 自下而上) + AND(1bpp 全 0，透明由 alpha 通道决定)。
    这是 Windows 任务栏与 exe 资源加载器兼容性最好的格式，避免全 PNG-ICO 在小尺寸提取失败。
    """
    size = qimg.width()
    bpl = qimg.bytesPerLine()
    px = bytes(qimg.bits())
    # QImage 内存是自上而下(B,G,R,A)；BMP/ICO 要求自下而上，逐行翻转
    rows = [px[y * bpl:(y + 1) * bpl] for y in range(size - 1, -1, -1)]
    xor = b"".join(rows)
    and_row = ((size + 31) // 32) * 4
    and_mask = b"\x00" * (and_row * size)
    bi_size_image = len(xor) + len(and_mask)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0,
                         bi_size_image, 0, 0, 0, 0)
    return header + xor + and_mask


def assemble_ico(path: Path, cat: QImage) -> None:
    images = [render(cat, s) for s in SIZES]
    entries = [(s, _bmp_entry(img)) for s, img in zip(SIZES, images)]
    with path.open("wb") as f:
        f.write(struct.pack("<HHH", 0, 1, len(entries)))
        offset = 6 + 16 * len(entries)
        for size, data in entries:
            w = 0 if size >= 256 else size
            f.write(struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(data), offset))
            offset += len(data)
        for _, data in entries:
            f.write(data)


def _validate_ico(path: Path) -> bool:
    data = path.read_bytes()
    if len(data) < 6:
        return False
    _, _, cnt = struct.unpack("<HHH", data[:6])
    off = 6
    ok = True
    for _ in range(cnt):
        w, h, _, _, planes, bpp, sz, o = struct.unpack("<BBBBHHII", data[off:off + 16])
        w = 256 if w == 0 else w
        # 校验目录指向的数据块长度与声明一致，且 BITMAPINFOHEADER 尺寸=40、位深=32
        if o + sz > len(data):
            ok = False
            break
        bi_size, bi_w, bi_h, bi_planes, bi_bpp = struct.unpack("<IiiHH", data[o:o + 16])
        if bi_size != 40 or bi_bpp != 32 or bi_planes != 1:
            ok = False
            break
        off += 16
    return ok and cnt == len(SIZES)


def main() -> int:
    if not SRC.exists():
        sys.stderr.write(f"源图缺失：{SRC}\n")
        return 1
    img = remove_bg(QImage(str(SRC)))
    img = smooth_mask(img, radius=3)
    img = remove_green(img)
    img = remove_residual_bg(img)
    cat = tight_crop(img)
    big = render(cat, 512)
    big.save(str(PNG), "PNG")
    assemble_ico(ICO, cat)
    ok = _validate_ico(ICO)
    w, h = cat.width(), cat.height()
    ba, bpl = _buffer(cat)
    opaque = sum(1 for y in range(h) for x in range(w) if ba[y * bpl + x * 4 + 3] > 10)
    total = w * h
    print("ico valid:", ok, ICO, ICO.stat().st_size, "sizes:", SIZES)
    print("png:", PNG, PNG.stat().st_size)
    print(f"抠图统计: 不透明 {opaque}/{total} ({100*opaque/total:.1f}%)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
