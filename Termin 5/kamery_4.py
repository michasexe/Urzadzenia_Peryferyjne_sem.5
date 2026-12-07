import cv2
import datetime
import os
import re
import shutil
import subprocess
from collections import deque
from fractions import Fraction
from time import monotonic


ROZDZIELCZOSCI = ((320, 240), (640, 480), (800, 600), (1280, 720), (1920, 1080))
FORMATY = ("MJPG", "YUY2", "NV12")
KODY_FORMATOW = tuple(cv2.VideoWriter_fourcc(*format_obrazu) for format_obrazu in FORMATY)
FORMATY_FFMPEG = dict(zip(("mjpeg", "yuyv422", "nv12"), KODY_FORMATOW))
FORMATY_FFMPEG["mjpg"] = FORMATY_FFMPEG["mjpeg"]
FORMATY_FFMPEG["yuy2"] = FORMATY_FFMPEG["yuyv422"]
PODPOWIEDZI = (
    "P Foto | N Film | D Ruch | Q/Esc Wyjscie",
    "R Rozdz. | C Format | E/T Eksp. | A Auto",
    "+/- lub G/H Zoom | J/K Jasn. | U/I Kontr.",
    "1/2 Czulosc -/+ | X Reset",
)


def znajdz_urzadzenia(maks_indeks=5):
    """Wykrywa podłączone kamery USB w systemie Windows."""
    dostepne = []
    print("Skanowanie podłączonych kamer...")
    for idx in range(maks_indeks):
        cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW)
        if cap.isOpened():
            ret, _ = cap.read()
            if ret:
                w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                dostepne.append((idx, w, h))
            cap.release()
    return dostepne


def tryby_z_listy_ffmpeg(tekst):
    """Odczytaj pary rozmiar/FPS z listy DirectShow wypisywanej przez FFmpeg."""
    tryby = {}
    for wiersz in tekst.splitlines():
        format_strumienia = re.search(r"(?:pixel_format|vcodec)=(\w+)", wiersz)
        if not format_strumienia:
            continue
        kod = FORMATY_FFMPEG.get(format_strumienia.group(1).lower())
        if kod is None:
            continue
        for w, h, fps in re.findall(r"\bs=(\d+)x(\d+)\s+fps=(\d+(?:\.\d+)?(?:/\d+)?)", wiersz):
            rozmiar = (int(w), int(h))
            try:
                tempo = float(Fraction(fps))
            except (ValueError, ZeroDivisionError):
                continue
            if tempo > 0:
                tryby[rozmiar, kod] = max(tempo, tryby.get((rozmiar, kod), 0))
    return [(rozmiar, kod, fps) for (rozmiar, kod), fps in tryby.items()]


def odczytaj_tryby_kamery(cam_id):
    if os.name != "nt":
        return []
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg and os.path.isfile("ffmpeg.exe"):
        ffmpeg = os.path.abspath("ffmpeg.exe")
    if not ffmpeg:
        return []

    def zapytaj(arg):
        wynik = subprocess.run(
            [ffmpeg, "-hide_banner", "-nostdin", *arg],
            capture_output=True,
            timeout=6,
            encoding="utf-8",
            errors="replace",
        )
        # Wylistowanie urządzeń lub trybów kończy się przed rozpoczęciem nagrywania.
        return wynik.stderr

    try:
        lista = zapytaj(["-f", "dshow", "-list_devices", "true", "-i", "dummy"])
        wideo = False
        ostatnie_wideo = False
        urzadzenia = []
        for wiersz in lista.splitlines():
            if "DirectShow video devices" in wiersz:
                wideo = True
            elif "DirectShow audio devices" in wiersz:
                wideo = False
            nazwa = re.search(r'\]\s+"([^"]+)"(?:\s+\((video|audio|none)\))?\s*$', wiersz)
            alternatywna = re.search(r'Alternative name "([^"]+)"', wiersz)
            if nazwa:
                czy_wideo = nazwa.group(2) == "video" or (nazwa.group(2) is None and wideo)
                if czy_wideo:
                    urzadzenia.append([nazwa.group(1), nazwa.group(1)])
                ostatnie_wideo = czy_wideo
            elif alternatywna and urzadzenia and ostatnie_wideo:
                urzadzenia[-1][1] = alternatywna.group(1)
        if cam_id >= len(urzadzenia):
            return []
        nazwa, identyfikator = urzadzenia[cam_id]
        tekst = zapytaj(["-f", "dshow", "-list_options", "true", "-i", f"video={identyfikator}"])
    except (OSError, subprocess.TimeoutExpired):
        return []

    tryby = tryby_z_listy_ffmpeg(tekst)
    if tryby:
        print(f"Tryby zgłoszone przez FFmpeg dla: {nazwa}")
        for (w, h), kod, fps in sorted(tryby):
            print(f"  {w}x{h}  {podpis_formatu(kod)}  do {fps:g} kl./s")
    return tryby


def powieksz_kadr(klatka, zoom):
    """Realizuje zoom cyfrowy poprzez wycięcie środka i przeskalowanie."""
    if zoom <= 1.0:
        return klatka
    h, w = klatka.shape[:2]
    nowe_w, nowe_h = int(w / zoom), int(h / zoom)
    x1 = (w - nowe_w) // 2
    y1 = (h - nowe_h) // 2
    wycinek = klatka[y1:y1 + nowe_h, x1:x1 + nowe_w]
    return cv2.resize(wycinek, (w, h), interpolation=cv2.INTER_LINEAR)


def dostosuj_kontrast(obraz, mnoznik):
    if mnoznik == 1.0:
        return obraz
    return cv2.addWeighted(obraz, mnoznik, obraz, 0, 128 * (1 - mnoznik))


def policz_fps(znaczniki, teraz):
    znaczniki.append(teraz)
    while teraz - znaczniki[0] > 2:
        znaczniki.popleft()
    czas = znaczniki[-1] - znaczniki[0]
    return (len(znaczniki) - 1) / czas if czas >= 0.5 else None


def kod_strumienia(cap):
    kod = int(cap.get(cv2.CAP_PROP_FOURCC))
    return 0 if kod in (0, -1) else kod & 0xFFFFFFFF


def podpis_formatu(kod):
    if kod == 0:
        return "brak odczytu"
    if kod == 0xE436EB7D:
        return "RGB24"
    znaki = "".join(chr((kod >> i) & 255) for i in (0, 8, 16, 24))
    return znaki.strip() if znaki.isascii() and znaki.isprintable() else "inny format"


def rozmiar_strumienia(cap):
    if cap.isOpened():
        ret, klatka = cap.read()
        if ret and klatka is not None and klatka.size:
            return klatka.shape[1::-1]
    return None


def otworz_tryb(cam_id, rozdzielczosc, kod, wymagaj_formatu=False, fps=None):
    """Otwiera strumień po zmianie rozmiaru lub kodowania i sprawdza klatkę."""
    w, h = rozdzielczosc
    wymiary = [(cv2.CAP_PROP_FRAME_WIDTH, w), (cv2.CAP_PROP_FRAME_HEIGHT, h)]
    ustawienie_kodu = [(cv2.CAP_PROP_FOURCC, kod)] if kod else []
    parametry = [wartosc for para in wymiary + ustawienie_kodu for wartosc in para]
    if kod >= 2**31:
        parametry[-1] -= 2**32

    # Podanie kompletu przy otwieraniu pozwala negocjować oba parametry razem.
    if fps is None:
        cap = None
        try:
            cap = cv2.VideoCapture(cam_id, cv2.CAP_DSHOW, parametry)
            if rozmiar_strumienia(cap) == rozdzielczosc and (not kod or kod_strumienia(cap) == kod):
                return cap, rozdzielczosc
        except cv2.error:
            pass
        if cap is not None:
            cap.release()

    # W starszym DirectShow ustawienie rozmiaru może również zmienić FourCC.
    kolejnosci = [wymiary + ustawienie_kodu]
    if wymagaj_formatu and kod:
        kolejnosci.append(ustawienie_kodu + wymiary)
    # DirectShow przy zmianie FPS może ponownie otworzyć urządzenie.
    # FourCC również może zmienić ustawienia, więc sprawdzamy wynik po całej operacji.
    if fps is not None:
        tempo = [(cv2.CAP_PROP_FPS, fps)]
        kolejnosci = [tempo + ustawienia for ustawienia in kolejnosci]
        kolejnosci.insert(1, wymiary + tempo + ustawienie_kodu)
    for ustawienia in kolejnosci:
        cap = None
        try:
            cap = cv2.VideoCapture(cam_id, cv2.CAP_DSHOW)
            if cap.isOpened():
                for parametr, wartosc in ustawienia:
                    cap.set(parametr, wartosc)
                odebrany_rozmiar = rozmiar_strumienia(cap)
                if odebrany_rozmiar is not None and (
                    not wymagaj_formatu
                    or (odebrany_rozmiar == rozdzielczosc and kod_strumienia(cap) == kod)
                ):
                    return cap, odebrany_rozmiar
        except cv2.error:
            pass
        if cap is not None:
            cap.release()
    return None, None


def przelacz_format(cam_id, cap, rozdzielczosc, obecny_kod, tryby=()):
    """Znajdź następny format potwierdzony klatką i odczytem FourCC."""
    pozycja = KODY_FORMATOW.index(obecny_kod) if obecny_kod in KODY_FORMATOW else -1
    nastepne_kody = KODY_FORMATOW[pozycja + 1:] + KODY_FORMATOW[:max(0, pozycja)]

    if tryby:
        cap.release()
        kandydaci = [tryb for tryb in tryby if tryb[1] in nastepne_kody]
        kandydaci.sort(key=lambda tryb: (tryb[0] != rozdzielczosc, nastepne_kody.index(tryb[1])))
        return wyprobuj_tryby(cam_id, kandydaci)

    # DirectShow może przełączyć kod bez ponownego otwierania na aktualnym rozmiarze.
    try:
        if nastepne_kody and cap.set(cv2.CAP_PROP_FOURCC, nastepne_kody[0]):
            rozmiar = rozmiar_strumienia(cap)
            if rozmiar is not None and kod_strumienia(cap) == nastepne_kody[0]:
                return cap, rozmiar
    except cv2.error:
        pass
    cap.release()

    # Niektóre kamery udostępniają drugie kodowanie tylko w innym rozmiarze.
    zapasowy_rozmiar = (1280, 720) if rozdzielczosc == (640, 480) else (640, 480)
    for rozmiar in (rozdzielczosc, zapasowy_rozmiar):
        for kod in nastepne_kody:
            cap, odebrany_rozmiar = otworz_tryb(cam_id, rozmiar, kod, wymagaj_formatu=True)
            if cap is not None:
                return cap, odebrany_rozmiar
    return None, None


def wyprobuj_tryby(cam_id, tryby):
    for rozmiar, kod, fps in tryby:
        w, h = rozmiar
        print(f"Żądany tryb: {w}x{h}  {podpis_formatu(kod)}  {fps:g} kl./s")
        kamera, odebrany_rozmiar = otworz_tryb(cam_id, rozmiar, kod, wymagaj_formatu=True, fps=fps)
        if kamera is not None:
            return kamera, odebrany_rozmiar
    return None, None


def nanies_podpowiedzi(obraz):
    """Wyświetl skróty na dole obrazu. Wywołuj po skopiowaniu klatki do zapisu."""
    h, w = obraz.shape[:2]
    font = cv2.FONT_HERSHEY_SIMPLEX
    szerokosc = max(cv2.getTextSize(tekst, font, 0.42, 1)[0][0] for tekst in PODPOWIEDZI)
    skala = 0.42 * min(1.0, max(1, w - 18) / szerokosc)
    odstep = 15
    y = h - (len(PODPOWIEDZI) * odstep + 8)
    cv2.rectangle(obraz, (0, max(0, y - 2)), (w - 1, h - 1), (22, 22, 22), -1)
    for tekst in PODPOWIEDZI:
        cv2.putText(obraz, tekst, (9, y + 11), font, skala, (255, 255, 0), 1, cv2.LINE_AA)
        y += odstep


def opis_ekspozycji(cap):
    if cap.get(cv2.CAP_PROP_AUTO_EXPOSURE) == 1:
        return "AUTO"
    return f"{cap.get(cv2.CAP_PROP_EXPOSURE):g}"


def uruchom_podglad():
    kamery = znajdz_urzadzenia()
    if not kamery:
        print("Nie wykryto żadnej kamery USB!")
        return


    print("\nWykryte kamery:")
    for idx, w, h in kamery:
        print(f"  [{idx}] Kamera USB (domyślna rozdzielczość: {w}x{h})")


    wybor = input(f"\nWybierz numer kamery (domyślnie {kamery[0][0]}): ").strip()
    cam_id = int(wybor) if wybor.isdigit() else kamery[0][0]
    tryby = odczytaj_tryby_kamery(cam_id)
    dostepne_rozmiary = sorted({tryb[0] for tryb in tryby}) or ROZDZIELCZOSCI
    tempo_trybow = {(rozmiar, kod): fps for rozmiar, kod, fps in tryby}


    cap = cv2.VideoCapture(cam_id, cv2.CAP_DSHOW)
    if not cap.isOpened():
        print("Błąd otwarcia wybranej kamery.")
        return


    # Katalog na zapisane pliki
    os.makedirs("nagrania_lab7", exist_ok=True)


    # Zmienne stanu
    nagrywanie = False
    writer = None
    tryb_ruch = False
    zoom = 1.0
    kontrast = 1.0
    poprzednia_szara = None
    kodowanie = kod_strumienia(cap)
    ekspozycja = opis_ekspozycji(cap)
    pozycja_rozdzielczosci = -1
    czulosc = 6
    komunikat_trybu = ""
    czasy_klatek = deque()


    print("\n--- STEROWANIE W OKNIE PODGLĄDU ---")
    print("  [P] - Zrób zdjęcie (PNG i JPG)")
    print("  [N] - Start / Stop nagrywania wideo (AVI)")
    print("  [D] - Włącz / Wyłącz wykrywanie ruchu (Zadanie 2)")
    print("  [− / +] lub [G / H] - Zmniejsz / Zwiększ zoom cyfrowy")
    print("  [J / K] - Zmniejsz / Zwiększ jasność kamery")
    print("  [U / I] - Zmniejsz / Zwiększ kontrast cyfrowy")
    print("  [R] - Następna rozdzielczość kamery")
    print(f"  [C] - Następne kodowanie strumienia ({', '.join(FORMATY)})")
    print("  [E / T] - Skróć / Wydłuż ekspozycję    [A] - Autoekspozycja")
    print("  [1 / 2] - Zmniejsz / Zwiększ czułość wykrywania ruchu")
    print("  [X] - Resetuj zoom, jasność i kontrast")
    print("  [Q / ESC] - Wyjście")


    while True:
        ret, klatka = cap.read()
        if not ret:
            print("Utracono połączenie z kamerą.")
            break
        fps = policz_fps(czasy_klatek, monotonic())


        # 1. Zoom cyfrowy
        obraz = powieksz_kadr(klatka, zoom)
        obraz = dostosuj_kontrast(obraz, kontrast)


        # 2. Tryb wykrywania ruchu (Zadanie 2)
        status_ruchu = "BRAK"
        if tryb_ruch:
            szara = cv2.cvtColor(klatka, cv2.COLOR_BGR2GRAY)
            szara = cv2.GaussianBlur(szara, (21, 21), 0)


            if poprzednia_szara is None or poprzednia_szara.shape != szara.shape:
                poprzednia_szara = szara
            else:
                roznica = cv2.absdiff(poprzednia_szara, szara)
                prog_roznicy = 55 - 5 * czulosc
                prog = cv2.threshold(roznica, prog_roznicy, 255, cv2.THRESH_BINARY)[1]
                prog = cv2.dilate(prog, None, iterations=2)
                kontury, _ = cv2.findContours(prog, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)


                for k in kontury:
                    if cv2.contourArea(k) < 1200:  # Ignorowanie drobnych szumów
                        continue
                    (x, y, w_box, h_box) = cv2.boundingRect(k)
                    cv2.rectangle(obraz, (x, y), (x + w_box, y + h_box), (0, 255, 0), 2)
                    status_ruchu = "WYKRYTO RUCH!"


                # Płynna aktualizacja tła
                poprzednia_szara = cv2.addWeighted(poprzednia_szara, 0.85, szara, 0.15, 0)
        else:
            poprzednia_szara = None


        # Zapis klatki do pliku wideo (bez napisów HUD)
        klatka_do_zapisu = obraz.copy()
        if nagrywanie and writer is not None:
            writer.write(klatka_do_zapisu)


        # Nakładka informacyjna (HUD) na ekranie
        h, w = klatka.shape[:2]
        info = f"Zoom: {zoom:.1f}x | Ruch: {'ON' if tryb_ruch else 'OFF'} | Czulosc: {czulosc}/10"
        skala_info = 0.48 if w >= 400 else 0.38
        cv2.putText(obraz, info, (10, 25), cv2.FONT_HERSHEY_SIMPLEX, skala_info, (255, 255, 0), 1)
        tryb = f"{w}x{h} | OpenCV: {podpis_formatu(kodowanie)} | Eksp.: {ekspozycja}"
        cv2.putText(obraz, tryb, (10, 48), cv2.FONT_HERSHEY_SIMPLEX, skala_info, (255, 255, 0), 1)
        fps_wejsciowe = f"{fps:.1f}" if fps is not None else "pomiar..."
        tempo_trybu = tempo_trybow.get(((w, h), kodowanie))
        dane = f"FPS wej.: {fps_wejsciowe} | Kontr.: {kontrast:.1f}x"
        if tempo_trybu is not None:
            dane += f" | FFmpeg do: {tempo_trybu:g}"
        cv2.putText(obraz, dane, (10, 70), cv2.FONT_HERSHEY_SIMPLEX, skala_info, (255, 255, 0), 1)


        if tryb_ruch and status_ruchu == "WYKRYTO RUCH!":
            cv2.putText(obraz, status_ruchu, (10, 93), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)

        if komunikat_trybu:
            cv2.putText(obraz, komunikat_trybu, (10, 114), cv2.FONT_HERSHEY_SIMPLEX, 0.43, (255, 255, 0), 1)

        if nagrywanie:
            cv2.circle(obraz, (w - 20, 90), 6, (0, 0, 255), -1)
            cv2.putText(obraz, "REC", (w - 64, 95), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 0, 255), 2)


        nanies_podpowiedzi(obraz)
        cv2.imshow("Lab 7 - Kamera Cyfrowa", obraz)
        klawisz = chr(cv2.waitKey(1) & 0xFF).lower()
        if klawisz.isascii() and klawisz.isalnum():
            komunikat_trybu = ""


        if klawisz in ('q', '\x1b'):
            break
        elif klawisz == 'p':
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            plik_png = f"nagrania_lab7/foto_{ts}.png"
            plik_jpg = f"nagrania_lab7/foto_{ts}.jpg"
            cv2.imwrite(plik_png, klatka_do_zapisu)
            cv2.imwrite(plik_jpg, klatka_do_zapisu)
            print(f"[ZAPISANO ZDJĘCIE]: {plik_png} oraz {plik_jpg}")
        elif klawisz == 'n':
            if not nagrywanie:
                ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                plik_avi = f"nagrania_lab7/wideo_{ts}.avi"
                h, w = klatka_do_zapisu.shape[:2]
                fourcc = cv2.VideoWriter_fourcc(*'XVID')
                writer = cv2.VideoWriter(plik_avi, fourcc, 20.0, (w, h))
                if not writer.isOpened():
                    writer.release()
                    writer = None
                    print("Nie udało się otworzyć pliku AVI.")
                    continue
                nagrywanie = True
                print(f"[NAGRYWANIE START]: {plik_avi}")
            else:
                nagrywanie = False
                writer.release()
                writer = None
                print("[NAGRYWANIE STOP]: Plik zapisany.")
        elif klawisz == 'd':
            tryb_ruch = not tryb_ruch
        elif klawisz in ('1', '2'):
            krok = -1 if klawisz == '1' else 1
            czulosc = max(1, min(10, czulosc + krok))
            print(f"Czułość ruchu: {czulosc}/10.")
        elif klawisz in ('h', '+', '='):
            zoom = min(4.0, zoom + 0.2)
        elif klawisz in ('g', '-', '_'):
            zoom = max(1.0, zoom - 0.2)
        elif klawisz == 'j':
            jasnosc = cap.get(cv2.CAP_PROP_BRIGHTNESS)
            cap.set(cv2.CAP_PROP_BRIGHTNESS, jasnosc - 10)
            print(f"Jasność: {cap.get(cv2.CAP_PROP_BRIGHTNESS)}")
        elif klawisz == 'k':
            jasnosc = cap.get(cv2.CAP_PROP_BRIGHTNESS)
            cap.set(cv2.CAP_PROP_BRIGHTNESS, jasnosc + 10)
            print(f"Jasność: {cap.get(cv2.CAP_PROP_BRIGHTNESS)}")
        elif klawisz in ('u', 'i'):
            krok = -0.1 if klawisz == 'u' else 0.1
            kontrast = round(max(0.2, min(2.5, kontrast + krok)), 1)
            print(f"Kontrast cyfrowy: {kontrast:.1f}×")
        elif klawisz == 'x':
            zoom = 1.0
            kontrast = 1.0
            cap.set(cv2.CAP_PROP_BRIGHTNESS, 128)
            print("Zresetowano parametry obrazu.")
        elif klawisz in ('r', 'c'):
            if nagrywanie:
                print("Zatrzymaj nagrywanie klawiszem N przed zmianą trybu kamery.")
                komunikat_trybu = "Najpierw zatrzymaj film [N]."
                continue
            poprzedni_rozmiar = (w, h)
            if klawisz == 'r':
                if pozycja_rozdzielczosci == -1 and poprzedni_rozmiar in dostepne_rozmiary:
                    pozycja_rozdzielczosci = dostepne_rozmiary.index(poprzedni_rozmiar)
                pozycja_rozdzielczosci = (pozycja_rozdzielczosci + 1) % len(dostepne_rozmiary)
                rozdzielczosc = dostepne_rozmiary[pozycja_rozdzielczosci]
                cap.release()
                if tryby:
                    kandydaci = [tryb for tryb in tryby if tryb[0] == rozdzielczosc]
                    kandydaci.sort(key=lambda tryb: tryb[1] != kodowanie)
                    cap, rozmiar_klatki = wyprobuj_tryby(cam_id, kandydaci)
                else:
                    cap, rozmiar_klatki = otworz_tryb(cam_id, rozdzielczosc, kodowanie)
            else:
                rozdzielczosc = poprzedni_rozmiar
                print("Sprawdzam inne kodowania dostępne dla kamery…")
                cap, rozmiar_klatki = przelacz_format(cam_id, cap, rozdzielczosc, kodowanie, tryby)

            if cap is None:
                if klawisz == 'c':
                    komunikat_trybu = "Brak innego potwierdzonego formatu."
                    print("Kamera nie potwierdziła innego formatu w sprawdzonych rozdzielczościach.")
                else:
                    komunikat_trybu = "Rozdzielczosc niedostepna."
                print("Przywracam poprzedni lub domyślny strumień.")
                stare_fps = tempo_trybow.get((poprzedni_rozmiar, kodowanie))
                cap, rozmiar_klatki = otworz_tryb(cam_id, poprzedni_rozmiar, kodowanie, fps=stare_fps)
                if cap is None:
                    cap = cv2.VideoCapture(cam_id, cv2.CAP_DSHOW)
                    if not cap.isOpened():
                        print("Nie udało się ponownie otworzyć kamery.")
                        break
                    rozmiar_klatki = None  # Faktyczne wymiary pojawią się po odczycie klatki.

            kodowanie = kod_strumienia(cap)
            ekspozycja = opis_ekspozycji(cap)
            poprzednia_szara = None
            czasy_klatek.clear()
            if rozmiar_klatki is not None:
                w_nowe, h_nowe = rozmiar_klatki
                if klawisz == 'r' and rozmiar_klatki != rozdzielczosc and not komunikat_trybu:
                    komunikat_trybu = "Kamera wybrala inny rozmiar."
                if klawisz == 'c' and rozmiar_klatki != poprzedni_rozmiar and not komunikat_trybu:
                    komunikat_trybu = "Nowy format wymagal innej rozdzielczosci."
                print(f"Odbierany obraz: {w_nowe}x{h_nowe}, format według OpenCV: {podpis_formatu(kodowanie)}.")
        elif klawisz in ('e', 't'):
            poprzednia = cap.get(cv2.CAP_PROP_EXPOSURE)
            nowa = round(poprzednia) + (-1 if klawisz == 'e' else 1)
            byla_auto = cap.get(cv2.CAP_PROP_AUTO_EXPOSURE) == 1
            if byla_auto:
                cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0)
            if cap.set(cv2.CAP_PROP_EXPOSURE, nowa):
                ekspozycja = opis_ekspozycji(cap)
                print(f"Ekspozycja zgłaszana przez kamerę: {ekspozycja}.")
            else:
                if byla_auto:
                    cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)
                ekspozycja = opis_ekspozycji(cap)
                print("Sterownik odrzucił zmianę ekspozycji.")
        elif klawisz == 'a':
            if cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1) and cap.get(cv2.CAP_PROP_AUTO_EXPOSURE) == 1:
                print("Włączono automatyczną ekspozycję.")
            else:
                print("Sterownik nie potwierdził włączenia autoekspozycji.")
            ekspozycja = opis_ekspozycji(cap)


    if writer is not None:
        writer.release()
    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    uruchom_podglad()
