# Lokale Modelle f?r die Besuchererkennung

Die ONNX-Dateien stammen aus dem offiziellen OpenCV Model Zoo und werden unver?ndert
mit NexusEntry ausgeliefert.

- `face_detection_yunet_2023mar.onnx`: YuNet, Quelle
  <https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet>,
  MIT-Lizenz in `LICENSE-YuNet.txt`, SHA-256
  `8F2383E4DD3CFBB4553EA8718107FC0423210DC964F9F4280604804ED2552FA4`.
- `face_recognition_sface_2021dec.onnx`: SFace, Quelle
  <https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface>,
  Apache-2.0-Lizenz in `LICENSE-SFace.txt`, SHA-256
  `0BA9FBFA01B5270C96627C4EF784DA859931E02F04419C829E83484087C34E79`.

NexusEntry verarbeitet h?chstens ein Ereignis gleichzeitig, verkleinert das Bild f?r die
Erkennung auf maximal 640 Pixel Breite und beendet den Auswertungsprozess danach wieder.
