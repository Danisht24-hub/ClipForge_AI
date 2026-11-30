import cv2
from pathlib import Path

model_path = (
    "models/face_detection/"
    "face_detection_yunet_2026may.onnx"
)

detector = cv2.FaceDetectorYN.create(
    model_path,
    "",
    (320, 320),
    0.75,
    0.3,
    5000
)

cap = cv2.VideoCapture(
    "data/raw/speed_test.mp4"
)

cap.set(cv2.CAP_PROP_POS_MSEC, 15000)

success, frame = cap.read()
cap.release()

if not success:
    raise RuntimeError("Could not read video frame")

height, width = frame.shape[:2]

detector.setInputSize((width, height))

_, faces = detector.detect(frame)

if faces is not None:

    print(f"Detected {len(faces)} face(s)")

    for face in faces:

        x, y, w, h = face[:4].astype(int)

        confidence = float(face[-1])

        cv2.rectangle(
            frame,
            (x, y),
            (x + w, y + h),
            (0, 255, 0),
            3
        )

        cv2.putText(
            frame,
            f"Face: {confidence:.2%}",
            (x, max(20, y - 10)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (0, 255, 0),
            2
        )

        for i in range(5):

            px = int(face[4 + 2 * i])
            py = int(face[5 + 2 * i])

            cv2.circle(
                frame,
                (px, py),
                3,
                (0, 0, 255),
                -1
            )

        print(
            f"Position: ({x}, {y}) | "
            f"Size: {w}x{h} | "
            f"Confidence: {confidence:.4f}"
        )

else:
    print("No faces detected")

output = Path("output/debug/yunet_test.jpg")

output.parent.mkdir(
    parents=True,
    exist_ok=True
)

cv2.imwrite(str(output), frame)

print(f"Debug image saved: {output}")
