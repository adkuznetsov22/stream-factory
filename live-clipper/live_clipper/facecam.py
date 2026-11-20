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
