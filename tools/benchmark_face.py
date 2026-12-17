from pathlib import Path
import json
import sys
import time

import cv2


def main():
    if len(sys.argv) != 3:
        raise SystemExit("usage: benchmark_face.py IMAGE MODEL_DIR")
    image_path = Path(sys.argv[1])
    model_dir = Path(sys.argv[2])
    image = cv2.imread(str(image_path))
    if image is None:
        raise SystemExit(f"image not readable: {image_path}")

    started = time.perf_counter()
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
    model_load_ms = round((time.perf_counter() - started) * 1000)

    height, width = image.shape[:2]
    if width > 640:
        scale = 640 / width
        image = cv2.resize(
            image,
            (640, max(1, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    detector.setInputSize((image.shape[1], image.shape[0]))
    started = time.perf_counter()
    _status, faces = detector.detect(image)
    detect_ms = round((time.perf_counter() - started) * 1000)

    feature_ms = None
    face_count = 0 if faces is None else len(faces)
    if face_count:
        face = max(faces, key=lambda item: float(item[2] * item[3]))
        started = time.perf_counter()
        aligned = recognizer.alignCrop(image, face)
        recognizer.feature(aligned)
        feature_ms = round((time.perf_counter() - started) * 1000)

    print(
        json.dumps(
            {
                "opencv": cv2.__version__,
                "input": [image.shape[1], image.shape[0]],
                "modelLoadMs": model_load_ms,
                "faceDetectionMs": detect_ms,
                "faceCount": face_count,
                "featureMs": feature_ms,
                "totalInferenceMs": detect_ms + (feature_ms or 0),
            }
        )
    )


if __name__ == "__main__":
    main()
