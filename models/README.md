# Face recognition models

Unmodified ONNX models from the [OpenCV Model Zoo](https://github.com/opencv/opencv_zoo).

| File | Model | License | SHA-256 |
| --- | --- | --- | --- |
| `face_detection_yunet_2023mar.onnx` | YuNet | MIT (`LICENSE-YuNet.txt`) | `8F2383E4DD3CFBB4553EA8718107FC0423210DC964F9F4280604804ED2552FA4` |
| `face_recognition_sface_2021dec.onnx` | SFace | Apache 2.0 (`LICENSE-SFace.txt`) | `0BA9FBFA01B5270C96627C4EF784DA859931E02F04419C829E83484087C34E79` |

The models are loaded in a short-lived, low-priority process for each event and
unloaded afterwards.
