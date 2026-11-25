from pathlib import Path

_detector = None
MODEL = Path(__file__).parent / "models" / "yunet.onnx"


def _faces(img):
    """YuNet (small CNN shipped with OpenCV's model zoo): far more reliable than Haar cascades on game footage."""
    import cv2

    global _detector
    h, w = img.shape[:2]
    if _detector is None:
        _detector = cv2.FaceDetectorYN.create(str(MODEL), "", (w, h), 0.6, 0.3, 50)
    _detector.setInputSize((w, h))
    found = _detector.detect(img)[1]
    return [] if found is None else [tuple(float(v) for v in f[:4]) + (float(f[-1]),) for f in found]


def detect_facecam(image: Path) -> list[float] | None:
    """Find the streamer's webcam overlay on a stream frame: [x, y, w, h] as fractions of the frame, or None.

    Webcam overlays sit in a corner, so faces in the middle of the screen (or filling it: a full-screen camera) do not
    count; the face box is grown to a 16:9 overlay rectangle and pushed against the nearest edges."""
    import cv2

    img = cv2.imread(str(image))
    if img is None:
        return None
    h, w = img.shape[:2]
    best = None
    for x, y, fw, fh, score in _faces(img):
        cx, cy = (x + fw / 2) / w, (y + fh / 2) / h
        if (0.3 < cx < 0.7 and 0.15 < cy < 0.85) or fw / w > 0.25 or fw / w < 0.03:
            continue
        if best is None or score * fw > best[4] * best[2]:
            best = (x, y, fw, fh, score)
    if best is None:
        return None
    x, y, fw, fh, _ = best
    bw = min(max(fw * 3.0, w * 0.14), w * 0.42)
    bh = bw * 9 / 16
    if bh < fh * 1.6:
        bh = fh * 1.6
        bw = bh * 16 / 9
    bx, by = x + fw / 2 - bw / 2, y + fh / 2 - bh / 2
    bx, by = min(max(bx, 0), w - bw), min(max(by, 0), h - bh)
    if bx < w * 0.06:
        bx = 0
    if bx + bw > w * 0.94:
        bx = w - bw
    if by < h * 0.06:
        by = 0
    if by + bh > h * 0.94:
        by = h - bh
    return [round(float(v), 4) for v in (bx / w, by / h, bw / w, bh / h)]


def _static_edges(images: list):
    """Edges that stay in the same place across frames: borders of the overlay and HUD survive, moving game content and the face itself do not."""
    import cv2
    import numpy as np

    maps = [cv2.Canny(cv2.GaussianBlur(cv2.cvtColor(i, cv2.COLOR_BGR2GRAY), (3, 3), 0), 50, 130) > 0 for i in images]
    return np.mean(maps, axis=0) >= 0.5 if len(maps) >= 3 else maps[0]


def _border(edges, face, direction: str, w: int, h: int) -> int | None:
    """The nearest long straight static edge beyond the face in this direction (pixel coordinate), or None."""
    import numpy as np

    x, y, fw, fh = face
    if direction in ("left", "right"):
        top, bot = int(max(y - 0.25 * fh, 0)), int(min(y + 1.5 * fh, h))
        cols = range(int(x - 0.25 * fw), max(int(x - 2.4 * fw), -1), -1) if direction == "left" else range(int(x + 1.25 * fw), min(int(x + 3.4 * fw), w))
        for c in cols:
            if 0 <= c < w and np.mean(edges[top:bot, c]) >= 0.4:
                return c
        return None
    left, right = int(max(x - 0.5 * fw, 0)), int(min(x + 1.5 * fw, w))
    rows = range(int(y - 0.25 * fh), max(int(y - 1.6 * fh), -1), -1) if direction == "up" else range(int(y + 1.25 * fh), min(int(y + 2.6 * fh), h))
    for r in rows:
        if 0 <= r < h and np.mean(edges[r, left:right]) >= 0.4:
            return r
    return None


def detect_facecam_multi(images: list[Path]) -> list[float] | None:
    """The webcam overlay from several frames: the face must stay put (a game model or a studio guest moves), and the rectangle is taken from the
    overlay's real borders where there are any. Without a confident answer the caller keeps the plain layout: a wrong crop looks worse than none."""
    import cv2

    imgs = [i for i in (cv2.imread(str(p)) for p in images) if i is not None]
    if not imgs:
        return None
    h, w = imgs[0].shape[:2]
    imgs = [i if i.shape[:2] == (h, w) else cv2.resize(i, (w, h)) for i in imgs]
    per_frame = []
    for img in imgs:
        best = None
        for x, y, fw, fh, score in _faces(img):
            cx, cy = (x + fw / 2) / w, (y + fh / 2) / h
            if (0.3 < cx < 0.7 and 0.15 < cy < 0.85) or fw / w > 0.25 or fw / w < 0.03:
                continue
            if best is None or score * fw > best[4] * best[2]:
                best = (x, y, fw, fh, score)
        per_frame.append(best)
    seen = [f for f in per_frame if f]
    if len(seen) < max(2, len(imgs) // 2):
        return None
    mx, my = sum(f[0] + f[2] / 2 for f in seen) / len(seen), sum(f[1] + f[3] / 2 for f in seen) / len(seen)
    if any(abs(f[0] + f[2] / 2 - mx) > 0.05 * w or abs(f[1] + f[3] / 2 - my) > 0.07 * h for f in seen):
        return None   # the face wanders: not a fixed overlay
    fw, fh = sorted(f[2] for f in seen)[len(seen) // 2], sorted(f[3] for f in seen)[len(seen) // 2]
    face = (mx - fw / 2, my - fh / 2, fw, fh)
    edges = _static_edges(imgs)
    left, right = _border(edges, face, "left", w, h), _border(edges, face, "right", w, h)
    up, down = _border(edges, face, "up", w, h), _border(edges, face, "down", w, h)
    x0 = left if left is not None else (0 if face[0] < w * 0.12 else None)
    x1 = right if right is not None else (w if face[0] + fw > w * 0.88 else None)
    y0 = up if up is not None else (0 if face[1] < h * 0.12 else None)
    y1 = down if down is not None else (h if face[1] + fh > h * 0.88 else None)
    if None in (x0, x1, y0, y1):
        return None   # a border is missing: do not guess
    bw, bh = x1 - x0, y1 - y0
    if not (0.10 * w <= bw <= 0.45 * w and 0.8 <= bw / max(bh, 1) <= 2.6 and bh >= fh * 1.15):
        return None
    return [round(float(v), 4) for v in (x0 / w, y0 / h, bw / w, bh / h)]
