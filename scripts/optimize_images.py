#!/usr/bin/env python3
"""压缩 docs 下的图片，保持原文件名与路径不变，Markdown 引用无需改动。

用法:
  python scripts/optimize_images.py --dry-run              # 只预览，不写文件
  python scripts/optimize_images.py --limit 8              # 只处理前 8 张（试跑）
  python scripts/optimize_images.py                        # 全量处理
"""
import argparse
import io
import os
import sys
from PIL import Image, ImageOps

EXTS = ('.png', '.jpg', '.jpeg')
EXCLUDE_DIRS = {'.vitepress'}
EXCLUDE_PARTS = {
    os.path.join('docs', '.vitepress', 'dist'),
    os.path.join('docs', '.vitepress', 'cache'),
    os.path.join('docs', '.vitepress', 'public'),
    os.path.join('docs', 'public', 'healthy'),
    os.path.join('docs', 'public', 'pdf'),
}

# 平衡策略：横图/方图长边 2000、总像素 6MP；竖长图保宽度 1200、总像素 12MP
MAX_SIDE = 2000
MAX_PIXELS_WIDE = 6_000_000
LONG_WIDTH = 1200
MAX_PIXELS_LONG = 12_000_000
JPEG_QUALITY = 82
PNG_COLORS = 256


def is_excluded(path):
    p = path.replace('\\', '/')
    for part in EXCLUDE_PARTS:
        if p.startswith(part.replace('\\', '/') + '/'):
            return True
    return False


def scaled_size(w, h):
    if h > 2 * w:
        scale = min(1.0, LONG_WIDTH / w, (MAX_PIXELS_LONG / (w * h)) ** 0.5)
    else:
        scale = min(1.0, MAX_SIDE / max(w, h), (MAX_PIXELS_WIDE / (w * h)) ** 0.5)
    if scale >= 0.999:
        return None
    return max(1, round(w * scale)), max(1, round(h * scale))


def encode(im, ext):
    """在内存里编码，返回字节；不产生任何临时文件。"""
    if ext == '.png':
        has_alpha = im.mode in ('RGBA', 'LA') or (im.mode == 'P' and 'transparency' in im.info)
        if has_alpha:
            q = im.convert('RGBA').quantize(colors=PNG_COLORS, method=Image.Quantize.FASTOCTREE)
        else:
            q = im.convert('RGB').quantize(
                colors=PNG_COLORS, method=Image.Quantize.MEDIANCUT,
                dither=Image.Dither.FLOYDSTEINBERG)
        buf = io.BytesIO()
        q.save(buf, 'PNG', optimize=True)
        best = buf.getvalue()
        # 量化不一定总是更优，退回无损优化再比一次
        buf2 = io.BytesIO()
        im.save(buf2, 'PNG', optimize=True)
        if buf2.tell() < len(best):
            best = buf2.getvalue()
    else:
        buf = io.BytesIO()
        im.convert('RGB').save(buf, 'JPEG', quality=JPEG_QUALITY,
                               optimize=True, progressive=True)
        best = buf.getvalue()
    return best


def process(path, dry_run=False, out_root=None):
    before = os.path.getsize(path)
    target = path
    if out_root:
        target = os.path.join(out_root, os.path.relpath(path, 'docs'))
        os.makedirs(os.path.dirname(target), exist_ok=True)
    try:
        with Image.open(path) as src:
            src.load()
            im = ImageOps.exif_transpose(src)
            nw, nh = scaled_size(im.width, im.height) or (im.width, im.height)
            if (nw, nh) != (im.width, im.height):
                im = im.resize((nw, nh), Image.Resampling.LANCZOS)
            data = None if dry_run else encode(im, os.path.splitext(path)[1].lower())
            after = before if dry_run else len(data)
    except Exception as e:
        return before, before, 'error: %s' % e

    if dry_run:
        return before, before, 'dry'

    # 收益太小就不动，避免无意义重写
    if after > before * 0.95 or before - after < 2048:
        return before, before, 'skip'

    with open(target, 'wb') as f:
        f.write(data)
    return before, after, 'ok'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', default='docs')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--min-size', type=int, default=0, help='只处理大于该字节数的图片')
    ap.add_argument('--out-dir', default=None, help='结果写到该目录，不覆盖原文件（试跑用）')
    ap.add_argument('--skip-file', default=None, help='跳过文件中列出的路径（断点续跑用）')
    args = ap.parse_args()

    files = []
    for dp, dn, fn in os.walk(args.root):
        dn[:] = [d for d in dn if d not in EXCLUDE_DIRS]
        for n in fn:
            if n.lower().endswith(EXTS):
                p = os.path.join(dp, n)
                if not is_excluded(p):
                    files.append(p)
    if args.skip_file and os.path.exists(args.skip_file):
        with open(args.skip_file, encoding='utf-8') as f:
            skip = {l.strip().replace('\\', '/') for l in f if l.strip()}
        n0 = len(files)
        files = [p for p in files if p.replace('\\', '/') not in skip]
        print('跳过已完成: %d 张' % (n0 - len(files)))
    files.sort(key=lambda p: -os.path.getsize(p))
    if args.min_size:
        files = [p for p in files if os.path.getsize(p) > args.min_size]
    if args.limit:
        files = files[:args.limit]

    print('待处理: %d 张' % len(files))
    total_b = total_a = 0
    counts = {}
    for i, p in enumerate(files, 1):
        b, a, st = process(p, args.dry_run, args.out_dir)
        total_b += b
        total_a += a
        counts[st] = counts.get(st, 0) + 1
        if st == 'ok':
            print('  -%5.1f%%  %6.2f -> %6.2f MB  %s' %
                  ((1 - a / b) * 100, b / 1048576, a / 1048576, p), flush=True)
        elif st.startswith('error'):
            print('  ERROR', p, st, flush=True)
        if st == 'ok' and args.limit:
            pass
    print('-' * 60)
    print('原始合计: %.2f MB' % (total_b / 1048576))
    if not args.dry_run:
        print('压缩合计: %.2f MB  (降 %.1f%%)' %
              (total_a / 1048576, (1 - total_a / total_b) * 100 if total_b else 0))
    print('状态:', counts)


if __name__ == '__main__':
    main()
