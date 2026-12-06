import sys
import tkinter as tk
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic
from tkinter import ttk

import cv2
import numpy as np
from PIL import Image, ImageTk


OUTPUT_DIR = Path("nagrania")
RESOLUTIONS = {"640 × 480": (640, 480), "1280 × 720": (1280, 720)}
VIDEO_FPS = 20
MOTION_SIZE = (320, 240)
MIN_MOTION_AREA = 450
PREVIEW_SIZE = (680, 382)


def file_path(prefix, suffix):
    OUTPUT_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    return OUTPUT_DIR / f"{prefix}_{stamp}{suffix}"


def find_cameras():
    """Sprawdza indeksy 0–5, korzystając z jednego backendu na skan."""
    backends = (cv2.CAP_DSHOW, cv2.CAP_MSMF) if sys.platform == "win32" else (cv2.CAP_ANY,)
    for backend in backends:
        found = []
        for index in range(6):
            camera = cv2.VideoCapture(index, backend)
            try:
                if camera.isOpened():
                    found.append(index)
            finally:
                camera.release()
        if found:
            return found, backend
    return [], cv2.CAP_ANY


def fit_frame(frame, size):
    """Skaluje obraz proporcjonalnie i dopełnia go czarnymi pasami."""
    width, height = size
    source_height, source_width = frame.shape[:2]
    if (source_width, source_height) == size:
        return frame

    scale = min(width / source_width, height / source_height)
    new_width = max(1, round(source_width * scale))
    new_height = max(1, round(source_height * scale))
    interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
    resized = cv2.resize(frame, (new_width, new_height), interpolation=interpolation)
    left = (width - new_width) // 2
    top = (height - new_height) // 2
    canvas = np.zeros((height, width, 3), dtype=frame.dtype)
    canvas[top:top + new_height, left:left + new_width] = resized
    return canvas


def prepare_frame(frame, size, brightness, mirrored):
    if mirrored:
        frame = cv2.flip(frame, 1)
    if brightness > 0:
        frame = cv2.add(frame, (brightness, brightness, brightness, 0))
    elif brightness < 0:
        amount = -brightness
        frame = cv2.subtract(frame, (amount, amount, amount, 0))
    return fit_frame(frame, size)


def motion_gray(frame):
    small = cv2.resize(frame, MOTION_SIZE, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    return cv2.GaussianBlur(gray, (5, 5), 0)


def motion_boxes(previous, current, threshold):
    difference = cv2.absdiff(previous, current)
    _, mask = cv2.threshold(difference, threshold, 255, cv2.THRESH_BINARY)
    mask = cv2.dilate(mask, None, iterations=2)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    return [
        cv2.boundingRect(contour)
        for contour in contours
        if cv2.contourArea(contour) >= MIN_MOTION_AREA
    ]


def save_png(frame):
    path = file_path("zdjecie", ".png")
    success, encoded = cv2.imencode(".png", frame)
    if not success:
        raise OSError("Kodowanie PNG nie powiodło się.")
    path.write_bytes(encoded.tobytes())
    return path


class VideoRecording:
    """Zapisuje klatki w równych odstępach na osi czasu pliku AVI."""

    def __init__(self, frame):
        self.path = file_path("film", ".avi")
        self.draft_path = self.path.with_suffix(".part.avi")
        self.fps = VIDEO_FPS
        height, width = frame.shape[:2]
        codec = cv2.VideoWriter_fourcc(*"MJPG")
        self.writer = cv2.VideoWriter(str(self.draft_path), codec, self.fps, (width, height))
        try:
            if not self.writer.isOpened():
                raise OSError("Nie udało się otworzyć pliku AVI do zapisu.")
            self.writer.write(frame)
        except (OSError, cv2.error):
            self.abort()
            raise

        self.started_at = monotonic()
        self.frames_written = 1
        self.last_frame = frame

    def add_frame(self, frame):
        slot = int((monotonic() - self.started_at) * self.fps)
        # W pustych przedziałach powtarzamy najnowszą dostępną klatkę.
        while self.frames_written < slot:
            self.writer.write(self.last_frame)
            self.frames_written += 1
        if self.frames_written == slot:
            self.writer.write(frame)
            self.frames_written += 1
        self.last_frame = frame

    def finish(self):
        try:
            self.add_frame(self.last_frame)
        finally:
            self.writer.release()
        if not self.draft_path.exists() or self.draft_path.stat().st_size == 0:
            raise OSError("Powstał pusty plik AVI.")
        self.draft_path.replace(self.path)
        return self.path

    def abort(self):
        self.writer.release()
        self.draft_path.unlink(missing_ok=True)


class CameraApp:
    def __init__(self, root):
        self.root = root
        self.camera = None
        self.recording = None
        self.frame = None          # Obraz do zapisania, bez ramek ruchu.
        self.previous_gray = None
        self.motion_seen_at = 0
        self.read_failures = 0
        self.backend = cv2.CAP_ANY
        self.scan_results = Queue()

        root.title("Kamery cyfrowe – ćwiczenie 7")
        root.minsize(760, 580)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.status = tk.StringVar(value="Podłącz kamerę USB i kliknij „Wykryj kamery”.")
        self.details = tk.StringVar(value="Kamera: rozłączona")
        self.motion_status = tk.StringVar(value="Detekcja wyłączona")
        self.resolution = tk.StringVar(value="640 × 480")
        self.brightness = tk.IntVar(value=0)
        self.mirrored = tk.BooleanVar(value=False)
        self.detect_motion = tk.BooleanVar(value=False)
        self.threshold = tk.IntVar(value=25)
        self.build_gui()
        self.refresh()

    def build_gui(self):
        panel = ttk.Frame(self.root, padding=12)
        panel.pack(fill="both", expand=True)

        devices = ttk.Frame(panel)
        devices.pack(fill="x", pady=(0, 8))
        self.scan_button = ttk.Button(devices, text="Wykryj kamery", command=self.scan)
        self.scan_button.pack(side="left")
        self.camera_list = ttk.Combobox(devices, width=13, state="readonly")
        self.camera_list.pack(side="left", padx=6)
        self.connect_button = ttk.Button(devices, text="Połącz", command=self.connect, state="disabled")
        self.connect_button.pack(side="left")
        self.disconnect_button = ttk.Button(
            devices, text="Rozłącz", command=self.disconnect, state="disabled"
        )
        self.disconnect_button.pack(side="left", padx=6)
        ttk.Label(devices, textvariable=self.details).pack(side="right")

        preview_box = tk.Frame(panel, background="#181e26", height=PREVIEW_SIZE[1])
        preview_box.pack(fill="both", expand=True)
        preview_box.pack_propagate(False)
        self.preview = tk.Label(
            preview_box, text="Podgląd kamery", background="#181e26", foreground="#ffffff"
        )
        self.preview.pack(expand=True)

        settings = ttk.Frame(panel)
        settings.pack(fill="x", pady=(9, 4))
        ttk.Label(settings, text="Rozmiar zapisu").pack(side="left")
        self.resolution_list = ttk.Combobox(
            settings, textvariable=self.resolution, values=tuple(RESOLUTIONS), width=12,
            state="readonly"
        )
        self.resolution_list.bind("<<ComboboxSelected>>", lambda event: self.reset_motion())
        self.resolution_list.pack(side="left", padx=(5, 14))
        ttk.Label(settings, text="Jasność cyfrowa").pack(side="left")
        tk.Scale(
            settings, from_=-80, to=80, orient="horizontal", variable=self.brightness, length=145
        ).pack(side="left", padx=(4, 12))
        ttk.Checkbutton(settings, text="Odbicie lustrzane", variable=self.mirrored).pack(side="left")

        motion = ttk.Frame(panel)
        motion.pack(fill="x", pady=(0, 8))
        ttk.Checkbutton(
            motion, text="Wykrywaj ruch", variable=self.detect_motion, command=self.reset_motion
        ).pack(side="left")
        ttk.Label(motion, text="Próg zmian").pack(side="left", padx=(15, 3))
        tk.Scale(
            motion, from_=5, to=100, orient="horizontal", variable=self.threshold, length=145
        ).pack(side="left")
        ttk.Label(motion, textvariable=self.motion_status).pack(side="left", padx=12)

        actions = ttk.Frame(panel)
        actions.pack(fill="x")
        self.photo_button = ttk.Button(actions, text="Zrób zdjęcie (PNG)", command=self.photo)
        self.photo_button.pack(side="left")
        self.record_button = ttk.Button(actions, text="Nagraj film (AVI)", command=self.toggle_record)
        self.record_button.pack(side="left", padx=6)
        self.photo_button.state(["disabled"])
        self.record_button.state(["disabled"])
        ttk.Label(actions, text="Pliki trafiają do folderu „nagrania”.").pack(side="right")
        ttk.Label(panel, textvariable=self.status, wraplength=720).pack(fill="x", pady=(8, 0))

    def scan(self):
        self.disconnect()
        self.scan_button.state(["disabled"])
        self.connect_button.state(["disabled"])
        self.camera_list.configure(values=())
        self.camera_list.set("")
        self.status.set("Wykrywanie kamer…")
        Thread(target=self.scan_in_background, daemon=True).start()
        self.root.after(100, self.show_scan_results)

    def scan_in_background(self):
        try:
            self.scan_results.put(find_cameras())
        except cv2.error:
            self.scan_results.put(([], cv2.CAP_ANY))

    def show_scan_results(self):
        try:
            cameras, self.backend = self.scan_results.get_nowait()
        except Empty:
            self.root.after(100, self.show_scan_results)
            return
        self.scan_button.state(["!disabled"])
        self.camera_list.configure(values=[f"Kamera {index}" for index in cameras])
        if cameras:
            self.camera_list.current(0)
            self.connect_button.state(["!disabled"])
            self.status.set("Wybierz kamerę z listy i kliknij „Połącz”.")
        else:
            self.status.set("Brak dostępnych kamer. Sprawdź kabel, uprawnienia i inne aplikacje.")

    def connect(self):
        index = int(self.camera_list.get().split()[-1])
        self.disconnect()
        try:
            camera = cv2.VideoCapture(index, self.backend)
        except cv2.error as error:
            self.status.set(f"Błąd kamery: {error}")
            return
        if not camera.isOpened():
            camera.release()
            self.status.set("Nie można otworzyć kamery. Wykryj urządzenia ponownie.")
            return
        self.camera = camera
        self.read_failures = 0
        self.disconnect_button.state(["!disabled"])
        self.details.set(f"Kamera {index}: połączona")
        self.status.set(f"Połączono z kamerą o numerze {index}.")

    def disconnect(self):
        was_recording = self.recording is not None
        saved = self.stop_recording() if was_recording else None
        if self.camera is not None:
            self.camera.release()
            self.camera = None
            if not was_recording:
                self.status.set("Kamera rozłączona.")
        self.frame = None
        self.reset_motion()
        self.preview.configure(image="", text="Podgląd kamery")
        self.preview.image = None
        self.photo_button.state(["disabled"])
        self.record_button.state(["disabled"])
        self.disconnect_button.state(["disabled"])
        self.details.set("Kamera: rozłączona")
        return saved

    def reset_motion(self):
        self.previous_gray = None
        self.motion_seen_at = 0
        self.motion_status.set("Czekam na klatki" if self.detect_motion.get() else "Detekcja wyłączona")

    def show_motion(self, preview, frame):
        # Analiza używa obrazu sprzed regulacji jasności i odbicia.
        gray = motion_gray(frame)
        if self.previous_gray is not None:
            boxes = motion_boxes(self.previous_gray, gray, self.threshold.get())
            width, height = MOTION_SIZE
            preview_height, preview_width = preview.shape[:2]
            for x, y, w, h in boxes:
                if self.mirrored.get():
                    x = width - x - w
                top_left = (x * preview_width // width, y * preview_height // height)
                bottom_right = ((x + w) * preview_width // width, (y + h) * preview_height // height)
                cv2.rectangle(preview, top_left, bottom_right, (65, 230, 90), 2)
            if boxes:
                self.motion_seen_at = monotonic()
            self.motion_status.set(
                "Wykryto ruch" if monotonic() - self.motion_seen_at < 0.6 else "Brak ruchu"
            )
        self.previous_gray = gray

    def refresh(self):
        if self.camera is not None:
            try:
                success, frame = self.camera.read()
            except cv2.error:
                success, frame = False, None
            if success and frame is not None and frame.size:
                self.read_failures = 0
                self.update_frame(frame)
            else:
                self.read_failures += 1
                if self.read_failures >= 8:
                    saved = self.disconnect()
                    message = "Utracono obraz z kamery. Sprawdź połączenie i wykryj ją ponownie."
                    if saved:
                        message += f" Zapisano {saved.name}."
                    self.status.set(message)
        self.root.after(10, self.refresh)

    def update_frame(self, source):
        size = RESOLUTIONS[self.resolution.get()]
        self.frame = prepare_frame(source, size, self.brightness.get(), self.mirrored.get())
        if self.recording is not None:
            try:
                self.recording.add_frame(self.frame)
            except cv2.error as error:
                try:
                    self.recording.abort()
                except OSError:
                    pass
                self.end_recording_ui()
                self.status.set(f"Błąd zapisu AVI: {error}")
        self.photo_button.state(["!disabled"])
        self.record_button.state(["!disabled"])
        source_height, source_width = source.shape[:2]
        self.details.set(f"Wejście {source_width} × {source_height}   /   Zapis {size[0]} × {size[1]}")

        # Analizujemy ten sam kadr i proporcje co w podglądzie.
        preview = fit_frame(self.frame, PREVIEW_SIZE).copy()
        if self.detect_motion.get():
            unadjusted = fit_frame(fit_frame(source, size), PREVIEW_SIZE)
            self.show_motion(preview, unadjusted)
        rgb = cv2.cvtColor(preview, cv2.COLOR_BGR2RGB)
        self.preview.image = ImageTk.PhotoImage(Image.fromarray(rgb))
        self.preview.configure(image=self.preview.image, text="")

    def photo(self):
        if self.frame is None:
            return
        try:
            path = save_png(self.frame)
            self.status.set(f"Zapisano zdjęcie: {path}")
        except (OSError, cv2.error) as error:
            self.status.set(f"Błąd zapisu zdjęcia: {error}")

    def toggle_record(self):
        if self.recording is not None:
            self.stop_recording()
        elif self.frame is not None:
            try:
                self.recording = VideoRecording(self.frame)
            except (OSError, cv2.error) as error:
                self.status.set(f"Błąd rozpoczęcia nagrania: {error}")
                return
            self.resolution_list.state(["disabled"])
            self.record_button.configure(text="Zatrzymaj nagrywanie")
            self.status.set(f"Nagrywanie… ({VIDEO_FPS} kl./s, bez dźwięku)")

    def end_recording_ui(self):
        self.recording = None
        self.resolution_list.state(["!disabled"])
        self.record_button.configure(text="Nagraj film (AVI)")

    def stop_recording(self):
        try:
            path = self.recording.finish()
            self.status.set(f"Zapisano film: {path}")
            return path
        except (OSError, cv2.error) as error:
            self.status.set(f"Błąd zakończenia nagrania: {error}")
            return None
        finally:
            self.end_recording_ui()

    def close(self):
        self.disconnect()
        self.root.destroy()


if __name__ == "__main__":
    window = tk.Tk()
    CameraApp(window)
    window.mainloop()