import cv2
import numpy as np
import datetime
import os


TYTUL_OKNA = "Podgląd Kamery"
SKROTY = (
    ("S", "Zapisz zdjecie"),
    ("V", "Nagraj / zatrzymaj"),
    ("M", "Detekcja ruchu"),
    ("A", "Filtr anaglifu"),
    ("+ / -", "Zoom cyfrowy"),
    ("1 / 2", "Jasnosc kamery"),
    ("3 / 4", "Kontrast kamery"),
    ("R", "Resetuj ustawienia"),
    ("Q / Esc", "Zamknij podglad"),
)


def wykryj_kamery(maks_indeks=5):
    """Wykrywa podłączone kamery USB w systemie Windows."""
    dostepne = []
    print("Sprawdzam, które kamery są dostępne…")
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


def zastosuj_zoom_cyfrowy(klatka, zoom):
    """Realizuje zoom cyfrowy poprzez wycięcie środka i przeskalowanie."""
    if zoom <= 1.0:
        return klatka
    h, w = klatka.shape[:2]
    nowe_w, nowe_h = int(w / zoom), int(h / zoom)
    x1 = (w - nowe_w) // 2
    y1 = (h - nowe_h) // 2
    wycinek = klatka[y1:y1 + nowe_h, x1:x1 + nowe_w]
    return cv2.resize(wycinek, (w, h), interpolation=cv2.INTER_LINEAR)


def stworz_anaglif(klatka, przesuniecie=15):
    """Tworzy stereoskopowy anaglif 3D (czerwony + cyjan) z pojedynczej klatki."""
    b, g, r = cv2.split(klatka)
    h, w = klatka.shape[:2]
    # Przesunięcie kanału czerwonego (lewe oko) względem cyjanowego (prawe oko)
    r_przesuniete = np.zeros_like(r)
    r_przesuniete[:, przesuniecie:] = r[:, :-przesuniecie]
    return cv2.merge([b, g, r_przesuniete])


def napisz(ekran, tekst, x, y, rozmiar=0.52, kolor=(225, 232, 240), grubosc=1):
    cv2.putText(
        ekran, tekst, (x, y), cv2.FONT_HERSHEY_SIMPLEX, rozmiar, kolor, grubosc, cv2.LINE_AA
    )


def rysuj_interfejs(obraz, cam_id, zoom, tryb_ruch, tryb_anaglif, wykryto_ruch, nagrywanie):
    """Składa podgląd i panel sterowania w obraz wyświetlany przez OpenCV."""
    h, w = obraz.shape[:2]
    skala = min(880 / w, 500 / h)
    rozmiar = (max(1, round(w * skala)), max(1, round(h * skala)))
    interpolacja = cv2.INTER_AREA if skala < 1 else cv2.INTER_LINEAR
    podglad = cv2.resize(obraz, rozmiar, interpolation=interpolacja)

    margines, gora, szer_panelu = 16, 76, 252
    szer_podgladu = max(540, rozmiar[0])
    wys_podgladu = max(438, rozmiar[1])
    panel_x = 2 * margines + szer_podgladu
    dol = gora + wys_podgladu
    ekran = np.full(
        (dol + margines, panel_x + szer_panelu + margines, 3),
        (24, 19, 15),
        dtype=np.uint8,
    )
    tlo_panelu = (44, 37, 31)
    kolor_tekstu = (225, 232, 240)
    przygaszony = (173, 162, 147)
    aktywny = (175, 222, 88)
    alarm = (142, 145, 255)
    linia = (67, 58, 51)

    napisz(ekran, "Podglad kamery", margines, 33, 0.89, kolor_tekstu, 2)
    napisz(ekran, f"Kamera {cam_id}   /   {w} x {h} px", margines, 56, kolor=przygaszony)
    cv2.rectangle(ekran, (margines, gora), (panel_x - margines - 1, dol - 1), (12, 10, 8), -1)
    x = margines + (szer_podgladu - rozmiar[0]) // 2
    y = gora + (wys_podgladu - rozmiar[1]) // 2
    ekran[y:y + rozmiar[1], x:x + rozmiar[0]] = podglad

    cv2.rectangle(ekran, (panel_x, gora), (panel_x + szer_panelu - 1, dol - 1), tlo_panelu, -1)
    x_panelu = panel_x + 16
    if nagrywanie:
        stan_zapisu, kolor_stanu = "Nagrywanie AVI", alarm
    else:
        stan_zapisu, kolor_stanu = "Podglad na zywo", aktywny
    cv2.circle(ekran, (x_panelu + 4, gora + 24), 4, kolor_stanu, -1, cv2.LINE_AA)
    napisz(ekran, stan_zapisu, x_panelu + 17, gora + 30, 0.58, kolor_stanu, 2)

    stan_ruchu = "Ruch w kadrze" if wykryto_ruch else "Monitorowanie"
    etykiety = (
        ("Zoom", f"{zoom:.1f}x", kolor_tekstu),
        ("Detekcja", stan_ruchu if tryb_ruch else "Wylaczona",
         aktywny if tryb_ruch else przygaszony),
        ("Anaglif", "Aktywny" if tryb_anaglif else "Wylaczony",
         aktywny if tryb_anaglif else przygaszony),
    )
    for nr, (etykieta, wartosc, kolor) in enumerate(etykiety):
        y = gora + 59 + nr * 22
        napisz(ekran, etykieta, x_panelu, y, kolor=przygaszony)
        napisz(ekran, wartosc, x_panelu + 96, y, kolor=kolor)

    cv2.line(ekran, (x_panelu, gora + 121), (panel_x + szer_panelu - 16, gora + 121), linia)
    napisz(ekran, "Skroty klawiaturowe", x_panelu, gora + 148, 0.55, kolor_tekstu, 2)
    for nr, (klawisz, opis) in enumerate(SKROTY):
        y = gora + 174 + nr * 27
        cv2.rectangle(ekran, (x_panelu, y - 15), (x_panelu + 65, y + 5), (69, 57, 46), -1)
        szer_tekstu = cv2.getTextSize(klawisz, cv2.FONT_HERSHEY_SIMPLEX, 0.46, 1)[0][0]
        napisz(ekran, klawisz, x_panelu + (66 - szer_tekstu) // 2, y, 0.46, aktywny)
        napisz(ekran, opis, x_panelu + 77, y, 0.48)
    return ekran


def main():
    print("\nStudio kamery")
    kamery = wykryj_kamery()
    if not kamery:
        print("Lista kamer jest pusta. Sprawdź połączenie i uruchom program ponownie.")
        return


    print("\nDostępne źródła obrazu")
    for idx, w, h in kamery:
        print(f"  {idx}  |  Kamera USB  |  {w} × {h} px")


    wybor = input(f"\nNumer kamery [Enter wybiera {kamery[0][0]}]: ").strip()
    cam_id = int(wybor) if wybor.isdigit() else kamery[0][0]


    cap = cv2.VideoCapture(cam_id, cv2.CAP_DSHOW)
    if not cap.isOpened():
        print(f"Nie udało się uruchomić podglądu z kamery {cam_id}.")
        return


    # Katalog na zapisane pliki
    os.makedirs("nagrania_lab7", exist_ok=True)


    # Zmienne stanu
    nagrywanie = False
    writer = None
    tryb_ruch = False
    tryb_anaglif = False
    zoom = 1.0
    poprzednia_szara = None


    print(f"\nPodgląd kamery {cam_id} gotowy. Skróty są obok obrazu.")
    print("Zdjęcia i filmy trafiają do folderu nagrania_lab7.")


    while True:
        ret, klatka = cap.read()
        if not ret:
            print("Podgląd przerwany. Kamera przestała przesyłać obraz.")
            break


        # 1. Zoom cyfrowy
        obraz = zastosuj_zoom_cyfrowy(klatka, zoom)


        # 2. Tryb Anaglif 3D (Zadanie 2)
        if tryb_anaglif:
            obraz = stworz_anaglif(obraz, przesuniecie=18)


        # 3. Tryb Wykrywanie Ruchu (Zadanie 2)
        wykryto_ruch = False
        if tryb_ruch:
            szara = cv2.cvtColor(klatka, cv2.COLOR_BGR2GRAY)
            szara = cv2.GaussianBlur(szara, (21, 21), 0)


            if poprzednia_szara is None:
                poprzednia_szara = szara
            else:
                roznica = cv2.absdiff(poprzednia_szara, szara)
                prog = cv2.threshold(roznica, 25, 255, cv2.THRESH_BINARY)[1]
                prog = cv2.dilate(prog, None, iterations=2)
                kontury, _ = cv2.findContours(prog, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)


                for k in kontury:
                    if cv2.contourArea(k) < 1200:  # Ignorowanie drobnych szumów
                        continue
                    (x, y, w_box, h_box) = cv2.boundingRect(k)
                    cv2.rectangle(obraz, (x, y), (x + w_box, y + h_box), (0, 255, 0), 2)
                    wykryto_ruch = True


                # Płynna aktualizacja tła
                poprzednia_szara = cv2.addWeighted(poprzednia_szara, 0.85, szara, 0.15, 0)
        else:
            poprzednia_szara = None


        # Zapis obrazu z kamery, bez panelu sterowania.
        klatka_do_zapisu = obraz.copy()
        if nagrywanie and writer is not None:
            writer.write(klatka_do_zapisu)


        ekran = rysuj_interfejs(
            obraz, cam_id, zoom, tryb_ruch, tryb_anaglif, wykryto_ruch, nagrywanie
        )
        cv2.imshow(TYTUL_OKNA, ekran)
        klawisz = cv2.waitKey(1) & 0xFF


        if klawisz in [ord('q'), ord('Q'), 27]:
            break
        elif klawisz in [ord('s'), ord('S')]:
            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            plik_png = f"nagrania_lab7/foto_{ts}.png"
            plik_jpg = f"nagrania_lab7/foto_{ts}.jpg"
            cv2.imwrite(plik_png, klatka_do_zapisu)
            cv2.imwrite(plik_jpg, klatka_do_zapisu)
            print(f"Zdjęcie gotowe w dwóch formatach: {plik_png} i {plik_jpg}")
        elif klawisz in [ord('v'), ord('V')]:
            if not nagrywanie:
                ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                plik_avi = f"nagrania_lab7/wideo_{ts}.avi"
                h, w = klatka_do_zapisu.shape[:2]
                fourcc = cv2.VideoWriter_fourcc(*'XVID')
                writer = cv2.VideoWriter(plik_avi, fourcc, 20.0, (w, h))
                nagrywanie = True
                print(f"Trwa zapis filmu: {plik_avi}")
            else:
                nagrywanie = False
                writer.release()
                writer = None
                print("Zakończono zapis filmu.")
        elif klawisz in [ord('m'), ord('M')]:
            tryb_ruch = not tryb_ruch
        elif klawisz in [ord('a'), ord('A')]:
            tryb_anaglif = not tryb_anaglif
        elif klawisz in [ord('+'), ord('=')]:
            zoom = min(4.0, zoom + 0.2)
        elif klawisz in [ord('-'), ord('_')]:
            zoom = max(1.0, zoom - 0.2)
        elif klawisz == ord('1'):
            jasnosc = cap.get(cv2.CAP_PROP_BRIGHTNESS)
            cap.set(cv2.CAP_PROP_BRIGHTNESS, jasnosc - 10)
            print(f"Poziom jasności kamery: {cap.get(cv2.CAP_PROP_BRIGHTNESS):g}")
        elif klawisz == ord('2'):
            jasnosc = cap.get(cv2.CAP_PROP_BRIGHTNESS)
            cap.set(cv2.CAP_PROP_BRIGHTNESS, jasnosc + 10)
            print(f"Poziom jasności kamery: {cap.get(cv2.CAP_PROP_BRIGHTNESS):g}")
        elif klawisz == ord('3'):
            kontrast = cap.get(cv2.CAP_PROP_CONTRAST)
            cap.set(cv2.CAP_PROP_CONTRAST, kontrast - 10)
            print(f"Poziom kontrastu kamery: {cap.get(cv2.CAP_PROP_CONTRAST):g}")
        elif klawisz == ord('4'):
            kontrast = cap.get(cv2.CAP_PROP_CONTRAST)
            cap.set(cv2.CAP_PROP_CONTRAST, kontrast + 10)
            print(f"Poziom kontrastu kamery: {cap.get(cv2.CAP_PROP_CONTRAST):g}")
        elif klawisz in [ord('r'), ord('R')]:
            zoom = 1.0
            cap.set(cv2.CAP_PROP_BRIGHTNESS, 128)
            cap.set(cv2.CAP_PROP_CONTRAST, 128)
            print("Przywrócono powiększenie 1,0× oraz ustawienia jasności i kontrastu.")


    if writer is not None:
        writer.release()
    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
