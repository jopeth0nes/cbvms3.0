"""Full-body person detection (YOLOv8n) for deriving torso crops.

Used to obtain a reliable torso region for uniform classification — the MTCNN
face box only covers the face, so a real person box is needed. Lazy-loads the
model on first use. CPU only. No new dependencies (ultralytics already present).
"""

from __future__ import annotations

from threading import RLock
from pathlib import Path
import os
from core.diagnostics import event

import cv2
import numpy as np

from core.model_safety import locked_model
from core.performance import measure

# Vertical slice of the person box used as the torso (fractions of body height).
_TORSO_TOP_FRAC = 0.20   # skip head/neck
_TORSO_BOT_FRAC = 0.65   # down through the shirt/torso
_MIN_CROP_PX = 32
# A pose torso must be at least this big to be trusted (rejects tiny/garbage detections on
# full-body shots; a real webcam chest crop is far larger). Below this the caller falls back.
_POSE_MIN_PX = 60

# COCO-17 pose keypoint indices used to anchor the torso.
_KP_L_SHOULDER, _KP_R_SHOULDER = 5, 6
_KP_L_HIP, _KP_R_HIP = 11, 12
_KP_CONF_MIN = 0.30

# Bare-skin HSV band for the "can't judge" guard — flags a crop that has drifted onto the
# face/neck instead of the shirt. OpenCV HSV: H 0-179, S/V 0-255. The band is deliberately
# tight around skin hues so a coloured polo is not mistaken for skin.
_SKIN_HSV_LO = (0, 50, 60)
_SKIN_HSV_HI = (25, 170, 255)
# A visible neckline is expected; abstain when most of the validated crop is skin.
MAX_TORSO_SKIN_FRACTION = 0.50


def skin_fraction(crop_bgr: np.ndarray) -> float:
    """Fraction (0..1) of a BGR crop that is bare-skin coloured.

    Used by the uniform abstain guard: a torso crop that has slipped onto the face/neck reads
    as predominantly skin. Ignore black pixels, but retain bright shirt pixels in the
    denominator: dropping white fabric inflates the ratio around an exposed neckline.
    This is a conservative colour heuristic, not skin segmentation.
    """
    if crop_bgr is None or crop_bgr.size == 0:
        return 0.0
    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    V = hsv[..., 2]
    body = V >= 35
    n_body = int(body.sum())
    if n_body < 50:
        return 0.0
    # Low-chroma, warm-lit white fabric shares skin's hue but is not skin. Require
    # appreciable saturation and a red chroma component as well. Hue alone was
    # labelling almost the entire white shirt as skin in the live webcam crop.
    cr = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2YCrCb)[..., 1]
    skin = (cv2.inRange(hsv, _SKIN_HSV_LO, _SKIN_HSV_HI) > 0) & (cr >= 135) & body
    return float(int(skin.sum())) / float(n_body)


def central_torso_skin_fraction(crop_bgr: np.ndarray) -> float:
    """Check the shirt interior so surrounding fabric cannot dilute a hand.

    Exclude the top quarter (neckline) and outer fifths (bare arms). This uses
    the existing colour heuristic, not a semantic hand/occlusion detector.
    A positive result warrants abstention, never a clothing violation.
    """
    if crop_bgr is None or crop_bgr.size == 0:
        return 0.0
    height, width = crop_bgr.shape[:2]
    return skin_fraction(crop_bgr[height // 4:, width // 5:width - width // 5])


def clamp_top_below_chin(
    box: list[int] | None,
    chin_y: int | float,
    face_h: int | float,
    frame_shape: tuple[int, ...],
    *,
    margin: float = 0.10,
) -> list[int] | None:
    """Force a torso box's TOP edge to sit below the chin (the hard face floor).

    The top is pushed DOWN only — never up — to at least ``chin_y + margin*face_h`` (a small
    margin below the chin to skip the neck). Because identity face detection is reliable every
    frame, this makes it geometrically impossible for the crop to include the face at any
    distance or pose. Returns a frame-clamped ``[x1,y1,x2,y2]``, or None if the result is
    smaller than ``_MIN_CROP_PX`` or off-frame.
    """
    if box is None:
        return None
    x1, y1, x2, y2 = [int(v) for v in box]
    H, W = int(frame_shape[0]), int(frame_shape[1])
    floor_top = int(chin_y + margin * face_h)
    y1 = max(y1, floor_top)                      # push the top DOWN only
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(W, x2), min(H, y2)
    if (x2 - x1) < _MIN_CROP_PX or (y2 - y1) < _MIN_CROP_PX:
        return None
    return [x1, y1, x2, y2]


class PersonDetector:
    """Detects persons via YOLOv8n (COCO class 0); returns boxes by area desc.

    Also provides a pose-anchored torso crop (YOLOv8-pose shoulders+hips) — far more stable
    than a fixed fraction of the person box, which drifts with pose/arms/sitting.
    """

    _MODEL_PATH = str(Path(__file__).resolve().parents[1] / "yolov8n.pt")
    _POSE_MODEL_PATH = str(Path(__file__).resolve().parents[1] / "yolov8n-pose.pt")
    # Lowered 0.40 -> 0.25 so a clearly-visible upright entrant isn't dropped frame-to-frame
    # (the live torso box must be present on every frame a person is visible). 0.25 is a
    # standard YOLO confidence floor; IoU/NMS unchanged so duplicate boxes are still merged.
    _CONF = 0.25
    _IOU = 0.50

    def __init__(self, *, backend: str | None = None) -> None:
        self._model_lock = RLock()
        self._model = None
        self.last_error = None
        self.use_pose = False  # optional; live geometry does not wait for pose
        self._load_failed = False
        self._pose_model = None
        self._pose_load_failed = False
        requested = (backend if backend is not None else
                     os.environ.get("CBVMS_BODY_YOLO_BACKEND", "cpu"))
        self.backend_requested = str(requested).strip().lower()
        if self.backend_requested not in {"cpu", "mps"}:
            self.last_error = f"Unsupported body YOLO backend: {self.backend_requested}"
            self.backend_requested = "cpu"
        self.backend_active = "cpu"
        self.backend_fallback_reason = ""
        self._fallback_attempted = False
        self._backend_initialized = False
        self._warm = False

    @staticmethod
    def _sync_mps(device):
        if device == "mps":
            import torch
            torch.mps.synchronize()

    @staticmethod
    def _model_device(model):
        try:
            return str(next(model.model.parameters()).device)
        except (AttributeError, StopIteration, TypeError):
            return "unknown"

    def _initialize_backend(self, model):
        """Select and verify model parameter placement once; CPU is the fallback."""
        if self._backend_initialized:
            return
        target = self.backend_requested
        if target == "mps":
            try:
                import torch
                if not torch.backends.mps.is_available():
                    raise RuntimeError("PyTorch MPS is unavailable")
                model.to(torch.device("mps"))
                actual = self._model_device(model)
                if not actual.startswith("mps"):
                    raise RuntimeError(f"YOLO parameters remained on {actual}")
                self.backend_active = "mps"
            except Exception as exc:
                reason = " ".join(str(exc).split())[:180]
                self.backend_fallback_reason = f"initialization: {type(exc).__name__}: {reason}"
                try:
                    model.to("cpu")
                    self.backend_active = ("cpu" if self._model_device(model).startswith("cpu")
                                           else "unverified")
                except Exception as move_exc:
                    self.backend_active = "unavailable"
                    self._fallback_attempted = True
                    self.backend_fallback_reason += "; cpu_move: " + type(move_exc).__name__
        else:
            try:
                model.to("cpu")
                self.backend_active = ("cpu" if self._model_device(model).startswith("cpu")
                                       else "unverified")
            except Exception as exc:
                self.backend_active = "unavailable"
                self.backend_fallback_reason = f"cpu_initialization: {type(exc).__name__}"
                self._fallback_attempted = True
        actual = self._model_device(model)
        event("yolo_backend", component="body", requested=self.backend_requested,
              active=self.backend_active, model_parameter_device=actual,
              fallback_reason=self.backend_fallback_reason or None)
        self._backend_initialized = True

    def _fallback_to_cpu(self, model, exc):
        """Change placement once; this failed frame is dropped, never retried."""
        if self.backend_active == "cpu" or self._fallback_attempted:
            return
        self._fallback_attempted = True
        reason = " ".join(str(exc).split())[:180]
        self.backend_fallback_reason = f"inference: {type(exc).__name__}: {reason}"
        try:
            model.to("cpu")
            self.backend_active = "cpu" if self._model_device(model).startswith("cpu") else "unverified"
        except Exception as move_exc:
            self.backend_active = "unavailable"
            move_reason = " ".join(str(move_exc).split())[:120]
            self.backend_fallback_reason += f"; cpu_move: {type(move_exc).__name__}: {move_reason}"
        event("yolo_backend_fallback", component="body", requested=self.backend_requested,
              active=self.backend_active, model_parameter_device=self._model_device(model),
              reason=self.backend_fallback_reason)

    def backend_status(self):
        return {"requested": self.backend_requested, "active": self.backend_active,
                "model_parameter_device": self._model_device(self._model) if self._model is not None else "not_loaded",
                "warm": self._warm, "fallback_reason": self.backend_fallback_reason or None}

    # ------------------------------------------------------------------
    # Models (lazy)
    # ------------------------------------------------------------------

    @locked_model
    def _ensure_model(self):
        if self._model is not None:
            return self._model
        if self._load_failed:
            return None
        try:
            if not Path(self._MODEL_PATH).is_file() or Path(self._MODEL_PATH).stat().st_size < 1024:
                raise RuntimeError(f"Missing or incomplete body weights: {self._MODEL_PATH}")
            event("model_asset", component="body", path=self._MODEL_PATH, provider="cpu")
            with measure("body_load"):
                from ultralytics import YOLO
                self._model = YOLO(self._MODEL_PATH)  # validated local weights only
            self._initialize_backend(self._model)
            return self._model
        except Exception as exc:
            print(f"[PersonDetector] model load failed: {exc}")
            self.last_error = str(exc)
            self._load_failed = True
            return None

    @locked_model
    def _ensure_pose_model(self):
        if self._pose_model is not None:
            return self._pose_model
        if self._pose_load_failed:
            return None
        try:
            if not Path(self._POSE_MODEL_PATH).is_file() or Path(self._POSE_MODEL_PATH).stat().st_size < 1024:
                raise RuntimeError(f"Missing or incomplete pose weights: {self._POSE_MODEL_PATH}")
            from ultralytics import YOLO
            self._pose_model = YOLO(self._POSE_MODEL_PATH)  # ~6 MB, auto-downloads once
            return self._pose_model
        except Exception as exc:
            print(f"[PersonDetector] pose model load failed: {exc}")
            self._pose_load_failed = True
            return None

    # ------------------------------------------------------------------
    # Detection
    # ------------------------------------------------------------------

    @locked_model
    def detect_persons(self, frame_bgr: np.ndarray) -> list[list[int]]:
        """Return person bounding boxes [x1,y1,x2,y2], largest area first."""
        model = self._ensure_model()
        if model is None or frame_bgr is None or frame_bgr.size == 0:
            return []
        if self._fallback_attempted and self.backend_active != "cpu":
            return []
        try:
            # Pass BGR directly — ultralytics expects BGR numpy frames.
            self._initialize_backend(model)
            device = self.backend_active
            if device not in {"cpu", "mps"}:
                raise RuntimeError("Body YOLO backend is unavailable")
            actual_before = self._model_device(model)
            if self.backend_active not in {"cpu", "mps"}:
                raise RuntimeError("Body YOLO placement unavailable or unverified")
            if not actual_before.startswith(device):
                raise RuntimeError(f"Body YOLO placement changed: expected {device}, got {actual_before}")
            with measure("body_inference"):
                self._sync_mps(device)
                results = model.predict(
                    frame_bgr, conf=self._CONF, iou=self._IOU, classes=[0],
                    device=device, verbose=False
                )
                self._sync_mps(device)
            actual_after = self._model_device(model)
            if not actual_after.startswith(device):
                raise RuntimeError(f"Body YOLO placement changed after inference: {actual_after}")
            boxes: list[list[int]] = []
            if results:
                for b in results[0].boxes:
                    x1, y1, x2, y2 = [int(v) for v in b.xyxy[0].tolist()]
                    boxes.append([x1, y1, x2, y2])
            boxes.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
            self.last_error = None
            if not self._warm:
                self._warm = True
                event("model_warmed", component="body", backend=self.backend_active,
                      model_parameter_device=actual_after)
            return boxes
        except Exception as exc:
            self.last_error = str(exc)
            self._fallback_to_cpu(model, exc)
            event("body_inference_failed", error=str(exc))
            print(f"[PersonDetector] detect error: {exc}")
            return []

    # ------------------------------------------------------------------
    # Torso geometry
    # ------------------------------------------------------------------

    @staticmethod
    def get_torso_box(
        person_box: list[int],
        *,
        top_frac: float = _TORSO_TOP_FRAC,
        bot_frac: float = _TORSO_BOT_FRAC,
    ) -> list[int]:
        """Torso bounding box in full-frame coords (for drawing). Not clamped."""
        x1, y1, x2, y2 = person_box
        ph = y2 - y1
        ty1 = int(y1 + ph * top_frac)
        ty2 = int(y1 + ph * bot_frac)
        return [int(x1), ty1, int(x2), ty2]

    def get_torso_crop(
        self,
        frame_bgr: np.ndarray,
        person_box: list[int],
        *,
        top_frac: float = _TORSO_TOP_FRAC,
        bot_frac: float = _TORSO_BOT_FRAC,
    ) -> np.ndarray | None:
        """Crop the torso region. Returns None if smaller than 32x32 px."""
        if frame_bgr is None or frame_bgr.size == 0:
            return None
        h, w = frame_bgr.shape[:2]
        tx1, ty1, tx2, ty2 = self.get_torso_box(person_box, top_frac=top_frac, bot_frac=bot_frac)
        tx1, ty1 = max(0, tx1), max(0, ty1)
        tx2, ty2 = min(w, tx2), min(h, ty2)
        if (tx2 - tx1) < _MIN_CROP_PX or (ty2 - ty1) < _MIN_CROP_PX:
            return None
        return frame_bgr[ty1:ty2, tx1:tx2]

    # ------------------------------------------------------------------
    # Pose-anchored torso (YOLOv8-pose shoulders + hips) — stable across pose
    # ------------------------------------------------------------------

    @locked_model
    def pose_torso_box(self, frame_bgr: np.ndarray, region: list[int] | None = None,
                       *, require_full_torso: bool = False) -> list[int] | None:
        """Tight torso/shirt box [x1,y1,x2,y2] in FRAME coords from shoulder+hip keypoints.

        `region` (a person box) restricts pose to that person — used live; pass None to run on
        the whole image (build). Returns None when pose is unreliable so the caller can fall back.
        """
        model = self._ensure_pose_model()
        if model is None or frame_bgr is None or frame_bgr.size == 0:
            return None
        H, W = frame_bgr.shape[:2]
        ox, oy = 0, 0
        img = frame_bgr
        if region is not None:
            rx1, ry1, rx2, ry2 = [int(v) for v in region]
            rx1, ry1 = max(0, rx1), max(0, ry1)
            rx2, ry2 = min(W, rx2), min(H, ry2)
            if (rx2 - rx1) < _MIN_CROP_PX or (ry2 - ry1) < _MIN_CROP_PX:
                return None
            img = frame_bgr[ry1:ry2, rx1:rx2]
            ox, oy = rx1, ry1

        try:
            results = model.predict(img, conf=0.25, verbose=False)
        except Exception as exc:
            print(f"[PersonDetector] pose error: {exc}")
            return None
        if not results:
            return None
        kpts = getattr(results[0], "keypoints", None)
        if kpts is None or kpts.data is None or len(kpts.data) == 0:
            return None
        data = kpts.data.cpu().numpy()  # (n_persons, 17, 3): x, y, conf
        if require_full_torso and len(data) != 1:
            return None  # Offline ingestion must not guess which pose belongs to the garment.

        # Pick the person with the strongest shoulder+hip keypoints.
        best, best_score = None, -1.0
        for person in data:
            score = float(person[_KP_L_SHOULDER, 2] + person[_KP_R_SHOULDER, 2]
                          + person[_KP_L_HIP, 2] + person[_KP_R_HIP, 2])
            if score > best_score:
                best_score, best = score, person
        if best is None:
            return None

        ls, rs = best[_KP_L_SHOULDER], best[_KP_R_SHOULDER]
        lh, rh = best[_KP_L_HIP], best[_KP_R_HIP]
        if ls[2] < _KP_CONF_MIN or rs[2] < _KP_CONF_MIN:
            return None  # need both shoulders to anchor the torso

        shoulder_w = abs(float(ls[0]) - float(rs[0])) or 1.0
        xs = [float(ls[0]), float(rs[0])]
        top = min(float(ls[1]), float(rs[1]))
        if lh[2] >= _KP_CONF_MIN and rh[2] >= _KP_CONF_MIN:
            xs += [float(lh[0]), float(rh[0])]
            bottom = max(float(lh[1]), float(rh[1]))
        else:
            if require_full_torso:
                return None
            bottom = top + 1.5 * shoulder_w  # hips out of frame (seated) → estimate torso height
        x1, x2 = min(xs), max(xs)

        padx = 0.08 * ((x2 - x1) if x2 > x1 else shoulder_w)
        x1 -= padx
        x2 += padx
        top -= 0.10 * shoulder_w  # nudge up for the collar

        x1 = max(0, int(round(x1 + ox)))
        y1 = max(0, int(round(top + oy)))
        x2 = min(W, int(round(x2 + ox)))
        y2 = min(H, int(round(bottom + oy)))
        if (x2 - x1) < _POSE_MIN_PX or (y2 - y1) < _POSE_MIN_PX:
            return None  # too small to be a reliable torso → caller falls back
        return [x1, y1, x2, y2]

    def pose_torso_crop(self, frame_bgr: np.ndarray, region: list[int] | None = None) -> np.ndarray | None:
        box = self.pose_torso_box(frame_bgr, region)
        if box is None:
            return None
        x1, y1, x2, y2 = box
        crop = frame_bgr[y1:y2, x1:x2]
        return crop if crop.size > 0 else None

    # ------------------------------------------------------------------
    # Face-anchored uniform region (robust to framing)
    # ------------------------------------------------------------------

    @staticmethod
    def get_uniform_region(
        face_box: list[int],
        frame_shape: tuple[int, ...],
        person_box: list[int] | None = None,
        *,
        down: float = 2.0,
        top_margin: float = 0.45,
        width_pad: float = 0.4,
    ) -> list[int] | None:
        """Chest/shirt box anchored to the detected face — the torso is directly below it.

        Face-anthropometry: torso width and chest position scale reliably with head size, so
        this tracks the chest at any distance. Unlike a fixed fraction of the person box (which
        lands on the face in a close-up shot where the body is cropped), anchoring to the face
        works for both close-up and full-body framing. Geometry:

          * top    = chin + ``top_margin``*face_h   (margin below the chin, skips the neck)
          * bottom = chin + ``down``*face_h
          * width  = face width plus ``width_pad`` on each side (1.8x by default),
                     intersected with the middle 60% of the matched person box.

        A full person box includes arms and background. Its central chest is the useful
        clothing region, particularly for a seated person with exposed shoulders. All
        bounds depend on geometry, never on which patch produces a preferred verdict.
        Require at least a quarter-face-height of visible shirt, not a thin frame-edge strip.

        Returns [x1,y1,x2,y2] or None if too small. This is the guaranteed fallback floor used
        by :meth:`chest_region`.
        """
        fx1, fy1, fx2, fy2 = [int(v) for v in face_box]
        fw, fh = fx2 - fx1, fy2 - fy1
        if fw <= 0 or fh <= 0:
            return None
        H, W = int(frame_shape[0]), int(frame_shape[1])
        cx = (fx1 + fx2) // 2

        top = int(fy2 + top_margin * fh)       # margin below the chin (skip the neck)
        bottom = int(fy2 + down * fh)          # down through the shirt
        half = int(fw * (0.5 + width_pad))
        left, right = cx - half, cx + half
        if person_box is not None:
            px1, py1, px2, py2 = [int(v) for v in person_box]
            inset = int((px2 - px1) * 0.20)
            left, right = max(left, px1 + inset), min(right, px2 - inset)
            top = max(top, py1)
            bottom = min(bottom, py2)           # never past the body

        left, top = max(0, left), max(0, top)
        right, bottom = min(W, right), min(H, bottom)
        if (right - left) < max(_MIN_CROP_PX, 0.75 * fw) or (bottom - top) < max(_MIN_CROP_PX, 0.25 * fh):
            return None
        return [left, top, right, bottom]

    # ------------------------------------------------------------------
    # Final chest region with a HARD face floor (single source of truth)
    # ------------------------------------------------------------------

    def chest_region(
        self,
        frame_bgr: np.ndarray,
        face_box: list[int],
        person_box: list[int] | None = None,
    ) -> tuple[list[int] | None, str]:
        """Visible central chest for classification; the caller must validate ownership.

        Optional pose can further restrict the face-anchored region. It cannot widen
        the crop back onto bare arms or move its top up onto the neck. An insufficient
        visible chest returns None instead of classifying a tiny strip or the face.
        """
        if frame_bgr is None or frame_bgr.size == 0 or face_box is None:
            return None, "none"
        fx1, fy1, fx2, fy2 = [int(v) for v in face_box]
        chin_y, face_h = fy2, (fy2 - fy1)
        if face_h <= 0:
            return None, "none"

        face_reg = self.get_uniform_region(face_box, frame_bgr.shape, person_box)
        if face_reg is None:
            return None, "none"

        # (a)/(b) pose — only when we can restrict pose to this person's box.
        if person_box is not None and self.use_pose:
            pose = self.pose_torso_box(frame_bgr, person_box)
            if pose is not None:
                restricted = [max(pose[0], face_reg[0]), max(pose[1], face_reg[1]),
                              min(pose[2], face_reg[2]), min(pose[3], face_reg[3])]
                clamped = clamp_top_below_chin(restricted, chin_y, face_h, frame_bgr.shape)
                if (clamped is not None and clamped[2]-clamped[0] >= 0.75*(fx2-fx1)
                        and clamped[3]-clamped[1] >= 0.25*face_h):
                    return clamped, "pose"

        # (c) face-derived chest box — guaranteed floor; works with or without a person box.
        clamped = clamp_top_below_chin(face_reg, chin_y, face_h, frame_bgr.shape)
        if clamped is not None:
            return clamped, "face"
        return None, "none"
