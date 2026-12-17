from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sys

import cv2
import numpy


def main() -> int:
    if len(sys.argv) != 3:
        print(json.dumps({"error": "usage: face_inference.py IMAGE MODEL_DIR"}))
        return 2
    try:
        os.nice(10)
    except OSError:
        pass

    # One thread: the call pipeline needs the remaining cores.
    cv2.setNumThreads(1)

    image_path = Path(sys.argv[1])
    model_dir = Path(sys.argv[2])
    image = cv2.imread(str(image_path))
    if image is None:
        raise RuntimeError("JPEG konnte nicht dekodiert werden.")

    detector = cv2.FaceDetectorYN.create(
        str(model_dir / "face_detection_yunet_2023mar.onnx"),
        "",
        (320, 320),
        0.80,
        0.30,
        5000,
    )
    recognizer = cv2.FaceRecognizerSF.create(
        str(model_dir / "face_recognition_sface_2021dec.onnx"),
        "",
    )

    height, width = image.shape[:2]
    if width > 640:
        scale = 640 / width
        image = cv2.resize(
            image,
            (640, max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    detector.setInputSize((image.shape[1], image.shape[0]))
    _status, faces = detector.detect(image)
    if faces is None or len(faces) == 0:
        print(json.dumps({"status": "no-face", "faceCount": 0}))
        return 0

    face = max(faces, key=lambda item: float(item[2] * item[3]))
    aligned = recognizer.alignCrop(image, face)
    embedding = recognizer.feature(aligned).reshape(-1).astype(numpy.float32)
    norm = float(numpy.linalg.norm(embedding))
    if not norm:
        raise RuntimeError("Leerer Gesichtsvektor.")
    embedding /= norm
    print(
        json.dumps(
            {
                "status": "candidate",
                "faceCount": int(len(faces)),
                "embedding": base64.b64encode(embedding.tobytes()).decode("ascii"),
            }
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"error": str(exc)}))
        raise SystemExit(1)
