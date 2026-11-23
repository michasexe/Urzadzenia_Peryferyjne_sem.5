import tkinter as tk
from tkinter import ttk, messagebox
from smartcard.System import readers
from smartcard.util import toHexString, toBytes

# Standardowa tablica znaków GSM 03.38 (7-bit default alphabet)
GSM7_BASIC = (
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)

GSM7_EXT = {
    0x0A: "\f",
    0x14: "^",
    0x28: "{",
    0x29: "}",
    0x2F: "\\",
    0x3C: "[",
    0x3D: "~",
    0x3E: "]",
    0x40: "|",
    0x65: "€",
}


def decode_gsm7_unpacked(raw_bytes: list[int]) -> str:
    """Dekoduje znaki GSM-7 zapisane po 1 bajcie na znak (np. nazwy w EF_ADN)."""
    out = []
    esc = False
    for b in raw_bytes:
        if b == 0xFF:
            break
        if esc:
            out.append(GSM7_EXT.get(b, " "))
            esc = False
        elif b == 0x1B:
            esc = True
        elif b < len(GSM7_BASIC):
            out.append(GSM7_BASIC[b])
        else:
            out.append("?")
    return "".join(out).strip()


def decode_gsm7_packed(raw_bytes: list[int], num_septets: int, skip_septets: int = 0) -> str:
    """Rozpakowuje i dekoduje 7-bitowy strumień GSM-7 z pola TP-UD wiadomości SMS."""
    septets = []
    for i in range(num_septets):
        bit_offset = i * 7
        byte_idx = bit_offset // 8
        bit_in_byte = bit_offset % 8
        if byte_idx >= len(raw_bytes):
            break
        val = (raw_bytes[byte_idx] >> bit_in_byte) & 0x7F
        if bit_in_byte > 1 and (byte_idx + 1) < len(raw_bytes):
            val |= (raw_bytes[byte_idx + 1] << (8 - bit_in_byte)) & 0x7F
        septets.append(val)

    out = []
    esc = False
    for s in septets[skip_septets:]:
        if esc:
            out.append(GSM7_EXT.get(s, " "))
            esc = False
        elif s == 0x1B:
            esc = True
        elif s < len(GSM7_BASIC):
            out.append(GSM7_BASIC[s])
        else:
            out.append("?")
    return "".join(out)


def decode_semi_octet_bcd(raw_bytes: list[int], max_digits: int | None = None) -> str:
    """Dekoduje numer zapisany w formacie Semi-Octet (odwrócony BCD)."""
    digits = []
    for b in raw_bytes:
        low = b & 0x0F
        high = (b >> 4) & 0x0F
        if low <= 9:
            digits.append(str(low))
        elif low == 0x0A:
            digits.append("*")
        elif low == 0x0B:
            digits.append("#")
        if high <= 9:
            digits.append(str(high))
        elif high == 0x0A:
            digits.append("*")
        elif high == 0x0B:
            digits.append("#")
    res = "".join(digits)
    if max_digits is not None:
        res = res[:max_digits]
    return res


def decode_scts(raw_bytes: list[int]) -> str:
    """Dekoduje 7-bajtowy znacznik czasu TP-SCTS z wiadomości SMS."""
    if len(raw_bytes) < 7:
        return "Brak"
    vals = []
    for b in raw_bytes[:6]:
        vals.append(f"{b & 0x0F}{(b >> 4) & 0x0F}")
    year, month, day, hour, minute, second = vals
    tz_byte = raw_bytes[6]
    sign = "-" if (tz_byte & 0x08) else "+"
    tz_quarters = ((tz_byte & 0x07) * 10) + ((tz_byte >> 4) & 0x0F)
    tz_hours = tz_quarters / 4.0
    return f"20{year}-{month}-{day} {hour}:{minute}:{second} (UTC{sign}{tz_hours:g})"


def parse_adn_record(rec_num: int, rec: list[int]) -> dict | None:
    """Parsuje pojedynczy rekord książki telefonicznej EF_ADN (6F3A)."""
    rec_len = len(rec)
    if rec_len < 14:
        return None
    footer_start = rec_len - 14
    bcd_len = rec[footer_start]
    if bcd_len in (0x00, 0xFF):
        return None  # Pusty rekord

    ton_npi = rec[footer_start + 1]
    num_bytes = rec[footer_start + 2 : footer_start + 12]
    # bcd_len obejmuje 1 bajt TON/NPI, więc sam numer ma max (bcd_len - 1) bajtów
    valid_num_bytes = num_bytes[: max(0, bcd_len - 1)]
    number = decode_semi_octet_bcd(valid_num_bytes)
    if (ton_npi & 0x70) == 0x10 and number:
        number = "+" + number

    alpha_bytes = rec[:footer_start]
    if alpha_bytes and alpha_bytes[0] == 0x80:
        # Kodowanie UCS-2 (UTF-16BE)
        raw_ucs = bytes(b for b in alpha_bytes[1:] if b != 0xFF)
        if len(raw_ucs) % 2 == 1:
            raw_ucs = raw_ucs[:-1]
        name = raw_ucs.decode("utf-16-be", errors="replace").strip()
    else:
        name = decode_gsm7_unpacked(alpha_bytes)

    return {
        "record": rec_num,
        "name": name or "(Bez nazwy)",
        "number": number or "(Brak numeru)",
    }


def parse_sms_record(rec_num: int, rec: list[int]) -> dict | None:
    """Parsuje 176-bajtowy rekord wiadomości SMS z pliku EF_SMS (6F3C)."""
    if not rec or len(rec) < 20:
        return None

    status_byte = rec[0]
    if (status_byte & 0x01) == 0:
        return None  # Wolne miejsce (0x00 lub 0xFF)

    status_map = {
        0x01: "Odebrany (przeczytany)",
        0x03: "Odebrany (nieprzeczytany)",
        0x05: "Wysłany",
        0x07: "Zapisany (roboczy)",
    }
    status_str = status_map.get(status_byte, f"Inny (0x{status_byte:02X})")

    try:
        smsc_len = rec[1]
        if smsc_len > 0 and (2 + smsc_len) < len(rec):
            smsc_ton = rec[2]
            smsc_num = decode_semi_octet_bcd(rec[3 : 2 + smsc_len])
            if (smsc_ton & 0x70) == 0x10 and smsc_num:
                smsc_num = "+" + smsc_num
        else:
            smsc_num = "Brak"

        idx = 2 + smsc_len
        pdu_type = rec[idx]
        idx += 1
        mti = pdu_type & 0x03
        udhi = bool(pdu_type & 0x40)

        if mti == 0:
            pdu_dir = "SMS-DELIVER (Odebrany)"
        elif mti == 1:
            pdu_dir = "SMS-SUBMIT (Wysłany)"
            idx += 1  # Pomijamy 1 bajt TP-MR (Message Reference)
        else:
            pdu_dir = f"PDU MTI={mti}"

        # Numer nadawcy (TP-OA) lub odbiorcy (TP-DA)
        addr_digits = rec[idx]
        idx += 1
        addr_ton = rec[idx]
        idx += 1
        addr_bytes_len = (addr_digits + 1) // 2
        addr_raw = rec[idx : idx + addr_bytes_len]
        idx += addr_bytes_len

        if (addr_ton & 0x70) == 0x50:
            # Nadawca alfanumeryczny (np. "mBank", "InPost") kodowany w GSM-7
            septets_count = (addr_digits * 4) // 7
            phone = decode_gsm7_packed(addr_raw, septets_count)
        else:
            phone = decode_semi_octet_bcd(addr_raw, max_digits=addr_digits)
            if (addr_ton & 0x70) == 0x10 and phone:
                phone = "+" + phone

        pid = rec[idx]
        idx += 1
        dcs = rec[idx]
        idx += 1

        if mti == 0:
            timestamp = decode_scts(rec[idx : idx + 7])
            idx += 7
        else:
            # Dla SMS-SUBMIT sprawdzamy pole Validity Period Format (bity 4..3)
            vpf = (pdu_type >> 3) & 0x03
            if vpf == 2:
                idx += 1
            elif vpf in (1, 3):
                idx += 7
            timestamp = "Brak (SMS wysłany)"

        udl = rec[idx]
        idx += 1
        ud_raw = rec[idx:]

        # Ustalenie kodowania tekstu z bajtu TP-DCS
        if (dcs & 0xC0) == 0x00:
            alpha_bits = (dcs >> 2) & 0x03
            encoding = {0: "GSM-7", 1: "8-bit", 2: "UCS-2"}.get(alpha_bits, "GSM-7")
        elif (dcs & 0xF0) in (0xC0, 0xD0):
            encoding = "GSM-7"
        elif (dcs & 0xF0) == 0xE0:
            encoding = "UCS-2"
        else:
            encoding = "8-bit" if (dcs & 0x04) else "GSM-7"

        # Dekodowanie treści (z uwzględnieniem ewentualnego nagłówka UDH)
        if encoding == "GSM-7":
            skip_septets = 0
            if udhi and udl > 0 and len(ud_raw) > 0:
                udhl = ud_raw[0]
                skip_septets = ((udhl + 1) * 8 + 6) // 7
            text = decode_gsm7_packed(ud_raw, udl, skip_septets=skip_septets)
        elif encoding == "UCS-2":
            start_off = 0
            if udhi and udl > 0 and len(ud_raw) > 0:
                start_off = 1 + ud_raw[0]
            raw_ucs = bytes(ud_raw[start_off:udl])
            text = raw_ucs.decode("utf-16-be", errors="replace")
        else:
            start_off = (1 + ud_raw[0]) if (udhi and udl > 0 and len(ud_raw) > 0) else 0
            text = bytes(ud_raw[start_off:udl]).decode("latin-1", errors="replace")

        return {
            "record": rec_num,
            "status": status_str,
            "pdu_type": pdu_dir,
            "phone": phone or "(Brak)",
            "smsc": smsc_num,
            "timestamp": timestamp,
            "encoding": f"{encoding} (DCS=0x{dcs:02X}, PID=0x{pid:02X})",
            "text": text,
            "raw_hex": toHexString(rec[: idx + min(len(ud_raw), udl)]),
        }
    except Exception as exc:
        return {
            "record": rec_num,
            "status": status_str,
            "pdu_type": "Błąd parsowania PDU",
            "phone": "-",
            "smsc": "-",
            "timestamp": "-",
            "encoding": "-",
            "text": f"Nie udało się zdekodować rekordu: {exc}",
            "raw_hex": toHexString(rec),
        }


class SimCardApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Czytnik Kart SIM (PC/SC & APDU) - Urządzenia Peryferyjne")
        self.geometry("950x650")
        self.minsize(820, 560)

        self.available_readers = []
        self.last_sw2 = 0x0F
        self.sms_items = {}

        self._build_ui()
        self.refresh_readers()

    def _build_ui(self):
        # --- Górny panel wyboru czytnika (Zadanie 2a i 2b) ---
        top_frame = ttk.LabelFrame(self, text="1. Czytnik PC/SC i karta SIM", padding=10)
        top_frame.pack(fill="x", padx=10, pady=(10, 5))

        ttk.Label(top_frame, text="Wybierz czytnik:").grid(row=0, column=0, sticky="w")
        self.reader_combo = ttk.Combobox(top_frame, state="readonly", width=55)
        self.reader_combo.grid(row=0, column=1, padx=8, sticky="ew")

        ttk.Button(top_frame, text="Odśwież czytniki", command=self.refresh_readers).grid(
            row=0, column=2, padx=4
        )
        ttk.Button(top_frame, text="Sprawdź kartę / ATR", command=self.check_atr).grid(
            row=0, column=3, padx=4
        )

        ttk.Label(top_frame, text="Opcjonalny PIN1:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.pin_entry = ttk.Entry(top_frame, width=15, show="*")
        self.pin_entry.grid(row=1, column=1, sticky="w", padx=8, pady=(8, 0))

        self.atr_var = tk.StringVar(value="ATR: (kliknij 'Sprawdź kartę / ATR')")
        ttk.Label(top_frame, textvariable=self.atr_var, foreground="#1a5fb4").grid(
            row=1, column=1, columnspan=3, sticky="e", pady=(8, 0)
        )
        top_frame.columnconfigure(1, weight=1)

        # --- Zakładki funkcjonalne ---
        notebook = ttk.Notebook(self)
        notebook.pack(fill="both", expand=True, padx=10, pady=8)

        # Zakładka 1: Konsola APDU (Zadanie 2c)
        tab_apdu = ttk.Frame(notebook, padding=10)
        notebook.add(tab_apdu, text="Komendy APDU (HEX / ASCII)")
        self._build_apdu_tab(tab_apdu)

        # Zakładka 2: Książka telefoniczna (Zadanie 2d)
        tab_contacts = ttk.Frame(notebook, padding=10)
        notebook.add(tab_contacts, text="Książka telefoniczna (EF_ADN)")
        self._build_contacts_tab(tab_contacts)

        # Zakładka 3: Wiadomości SMS (Zadanie 2e)
        tab_sms = ttk.Frame(notebook, padding=10)
        notebook.add(tab_sms, text="Wiadomości SMS (EF_SMS)")
        self._build_sms_tab(tab_sms)

    def _build_apdu_tab(self, parent):
        quick_frame = ttk.LabelFrame(parent, text="Szybkie komendy GSM 11.11", padding=6)
        quick_frame.pack(fill="x", pady=(0, 8))

        presets = [
            ("SELECT MF (3F00)", "A0 A4 00 00 02 3F 00"),
            ("SELECT DF_TELECOM (7F10)", "A0 A4 00 00 02 7F 10"),
            ("SELECT EF_ADN (6F3A)", "A0 A4 00 00 02 6F 3A"),
            ("SELECT EF_SMS (6F3C)", "A0 A4 00 00 02 6F 3C"),
            ("READ RECORD #1 (SMS)", "A0 B2 01 04 B0"),
        ]
        for label, cmd in presets:
            ttk.Button(
                quick_frame, text=label, command=lambda c=cmd: self.apdu_entry_var.set(c)
            ).pack(side="left", padx=3)

        ttk.Button(
            quick_frame,
            text="GET RESPONSE (ostatnie SW2)",
            command=lambda: self.apdu_entry_var.set(f"A0 C0 00 00 {self.last_sw2:02X}"),
        ).pack(side="left", padx=3)

        cmd_frame = ttk.Frame(parent)
        cmd_frame.pack(fill="x", pady=4)

        ttk.Label(cmd_frame, text="Komenda APDU (HEX):").pack(side="left")
        self.apdu_entry_var = tk.StringVar(value="A0 A4 00 00 02 3F 00")
        apdu_entry = ttk.Entry(cmd_frame, textvariable=self.apdu_entry_var, font=("Consolas", 11))
        apdu_entry.pack(side="left", fill="x", expand=True, padx=8)
        apdu_entry.bind("<Return>", lambda _: self.send_manual_apdu())

        ttk.Button(cmd_frame, text="Wyślij APDU", command=self.send_manual_apdu).pack(side="left")
        ttk.Button(
            cmd_frame,
            text="Wyczyść log",
            command=lambda: self.apdu_log.delete("1.0", tk.END),
        ).pack(side="left", padx=(4, 0))

        self.apdu_log = tk.Text(parent, font=("Consolas", 10), wrap="word")
        self.apdu_log.pack(fill="both", expand=True, pady=(6, 0))

    def _build_contacts_tab(self, parent):
        btn_bar = ttk.Frame(parent)
        btn_bar.pack(fill="x", pady=(0, 8))

        ttk.Button(
            btn_bar, text="Odczytaj książkę telefoniczną (6F3A)", command=self.load_contacts
        ).pack(side="left")
        self.contacts_info_var = tk.StringVar(value="Gotowy do odczytu.")
        ttk.Label(btn_bar, textvariable=self.contacts_info_var).pack(side="left", padx=12)

        cols = ("record", "name", "number")
        self.contacts_tree = ttk.Treeview(parent, columns=cols, show="headings")
        self.contacts_tree.heading("record", text="Nr rekordu")
        self.contacts_tree.heading("name", text="Nazwa kontaktu")
        self.contacts_tree.heading("number", text="Numer telefonu")

        self.contacts_tree.column("record", width=90, anchor="center")
        self.contacts_tree.column("name", width=320)
        self.contacts_tree.column("number", width=240)
        self.contacts_tree.pack(fill="both", expand=True)

    def _build_sms_tab(self, parent):
        btn_bar = ttk.Frame(parent)
        btn_bar.pack(fill="x", pady=(0, 8))

        ttk.Button(btn_bar, text="Odczytaj wiadomości SMS (6F3C)", command=self.load_sms).pack(
            side="left"
        )
        self.sms_info_var = tk.StringVar(value="Gotowy do odczytu.")
        ttk.Label(btn_bar, textvariable=self.sms_info_var).pack(side="left", padx=12)

        cols = ("record", "status", "pdu_type", "phone", "timestamp", "encoding")
        self.sms_tree = ttk.Treeview(parent, columns=cols, show="headings", height=10)
        self.sms_tree.heading("record", text="Rekord")
        self.sms_tree.heading("status", text="Status")
        self.sms_tree.heading("pdu_type", text="Typ PDU")
        self.sms_tree.heading("phone", text="Nadawca / Odbiorca")
        self.sms_tree.heading("timestamp", text="Data i czas (SCTS)")
        self.sms_tree.heading("encoding", text="Kodowanie")

        self.sms_tree.column("record", width=60, anchor="center")
        self.sms_tree.column("status", width=165)
        self.sms_tree.column("pdu_type", width=155)
        self.sms_tree.column("phone", width=140)
        self.sms_tree.column("timestamp", width=175)
        self.sms_tree.column("encoding", width=160)
        self.sms_tree.pack(fill="both", expand=True)
        self.sms_tree.bind("<<TreeviewSelect>>", self.on_sms_select)

        detail_frame = ttk.LabelFrame(parent, text="Szczegóły techniczne i treść zaznaczonego SMS-a", padding=8)
        detail_frame.pack(fill="both", expand=True, pady=(8, 0))

        self.sms_detail_text = tk.Text(detail_frame, height=8, font=("Consolas", 10), wrap="word")
        self.sms_detail_text.pack(fill="both", expand=True)

    # --- Logika komunikacji PC/SC ---

    def refresh_readers(self):
        try:
            self.available_readers = readers()
            names = [str(r) for r in self.available_readers]
            self.reader_combo["values"] = names
            if names:
                self.reader_combo.current(0)
            else:
                self.reader_combo.set("Brak podłączonych czytników PC/SC")
        except Exception as exc:
            messagebox.showerror("Błąd PC/SC", f"Nie udało się pobrać listy czytników:\n{exc}")

    def _connect_card(self):
        idx = self.reader_combo.current()
        if idx < 0 or idx >= len(self.available_readers):
            raise RuntimeError("Nie wybrano poprawnego czytnika kart.")
        conn = self.available_readers[idx].createConnection()
        conn.connect()
        return conn

    def _transmit_with_get_response(self, conn, apdu: list[int]) -> tuple[list[int], int, int]:
        data, sw1, sw2 = conn.transmit(apdu)
        if sw1 in (0x9F, 0x61):
            data, sw1, sw2 = conn.transmit([0xA0, 0xC0, 0x00, 0x00, sw2])
        return data, sw1, sw2

    def _verify_pin_if_provided(self, conn):
        pin = self.pin_entry.get().strip()
        if not pin:
            return
        if not pin.isdigit() or not (4 <= len(pin) <= 8):
            raise ValueError("Kod PIN musi składać się z 4–8 cyfr.")
        pin_bytes = [ord(c) for c in pin] + [0xFF] * (8 - len(pin))
        _, sw1, sw2 = conn.transmit([0xA0, 0x20, 0x00, 0x01, 0x08] + pin_bytes)
        if (sw1, sw2) != (0x90, 0x00):
            raise RuntimeError(f"Błąd weryfikacji PIN (SW={sw1:02X} {sw2:02X}).")

    def check_atr(self):
        try:
            conn = self._connect_card()
            atr = toHexString(conn.getATR())
            conn.disconnect()
            self.atr_var.set(f"ATR: {atr}")
        except Exception as exc:
            self.atr_var.set("ATR: Błąd połączenia z kartą")
            messagebox.showerror("Błąd karty", str(exc))

    def send_manual_apdu(self):
        raw_cmd = self.apdu_entry_var.get().strip()
        try:
            apdu = toBytes(raw_cmd)
            if len(apdu) < 4:
                raise ValueError("Komenda APDU musi mieć co najmniej 4 bajty (CLA INS P1 P2).")
            conn = self._connect_card()
            data, sw1, sw2 = conn.transmit(apdu)
            conn.disconnect()

            if sw1 in (0x9F, 0x61):
                self.last_sw2 = sw2

            hex_data = toHexString(data) if data else "(brak danych)"
            ascii_data = "".join(chr(b) if 32 <= b <= 126 else "." for b in data) if data else "(brak)"

            self.apdu_log.insert(
                tk.END,
                f">> TX (HEX):   {toHexString(apdu)}\n"
                f"<< RX (HEX):   {hex_data}\n"
                f"<< RX (ASCII): {ascii_data}\n"
                f"<< STATUS:     {sw1:02X} {sw2:02X}\n"
                f"{'-' * 65}\n",
            )
            self.apdu_log.see(tk.END)
        except Exception as exc:
            messagebox.showerror("Błąd wysyłania APDU", str(exc))

    def _read_linear_fixed_file(self, conn, file_id: list[int]) -> list[list[int]]:
        """Wybiera MF -> DF_TELECOM (7F10) -> wskazany plik EF i pobiera wszystkie jego rekordy."""
        self._verify_pin_if_provided(conn)

        for fid in ([0x3F, 0x00], [0x7F, 0x10], file_id):
            hdr, sw1, sw2 = self._transmit_with_get_response(
                conn, [0xA0, 0xA4, 0x00, 0x00, 0x02] + fid
            )
            if (sw1, sw2) != (0x90, 0x00):
                raise RuntimeError(
                    f"Nie udało się otworzyć pliku {fid[0]:02X}{fid[1]:02X} (SW={sw1:02X} {sw2:02X})."
                )

        if len(hdr) < 15:
            raise RuntimeError(f"Nieoczekiwany format nagłówka pliku: {toHexString(hdr)}")

        file_size = (hdr[2] << 8) | hdr[3]
        rec_len = hdr[14]
        if rec_len == 0:
            return []

        num_records = file_size // rec_len
        records = []
        for rec_no in range(1, num_records + 1):
            rec_data, sw1, sw2 = conn.transmit([0xA0, 0xB2, rec_no, 0x04, rec_len])
            if (sw1, sw2) == (0x90, 0x00):
                records.append(rec_data)
        return records

    def load_contacts(self):
        for item in self.contacts_tree.get_children():
            self.contacts_tree.delete(item)
        try:
            conn = self._connect_card()
            raw_records = self._read_linear_fixed_file(conn, [0x6F, 0x3A])
            conn.disconnect()

            found = 0
            for idx, rec in enumerate(raw_records, start=1):
                parsed = parse_adn_record(idx, rec)
                if parsed:
                    found += 1
                    self.contacts_tree.insert(
                        "", tk.END, values=(parsed["record"], parsed["name"], parsed["number"])
                    )
            self.contacts_info_var.set(
                f"Odczytano {found} zapisanych kontaktów (pojemność karty: {len(raw_records)})."
            )
        except Exception as exc:
            messagebox.showerror("Błąd odczytu kontaktów", str(exc))

    def load_sms(self):
        for item in self.sms_tree.get_children():
            self.sms_tree.delete(item)
        self.sms_items.clear()
        self.sms_detail_text.delete("1.0", tk.END)

        try:
            conn = self._connect_card()
            raw_records = self._read_linear_fixed_file(conn, [0x6F, 0x3C])
            conn.disconnect()

            found = 0
            for idx, rec in enumerate(raw_records, start=1):
                parsed = parse_sms_record(idx, rec)
                if parsed:
                    found += 1
                    row_id = self.sms_tree.insert(
                        "",
                        tk.END,
                        values=(
                            parsed["record"],
                            parsed["status"],
                            parsed["pdu_type"],
                            parsed["phone"],
                            parsed["timestamp"],
                            parsed["encoding"],
                        ),
                    )
                    self.sms_items[row_id] = parsed

            self.sms_info_var.set(
                f"Odczytano {found} wiadomości SMS (pojemność karty: {len(raw_records)})."
            )
        except Exception as exc:
            messagebox.showerror("Błąd odczytu SMS", str(exc))

    def on_sms_select(self, _event):
        selected = self.sms_tree.selection()
        if not selected:
            return
        sms = self.sms_items.get(selected[0])
        if not sms:
            return
        self.sms_detail_text.delete("1.0", tk.END)
        self.sms_detail_text.insert(
            tk.END,
            f"Rekord #{sms['record']} | Status: {sms['status']} | {sms['pdu_type']}\n"
            f"Numer: {sms['phone']} | Centrum SMS (SMSC): {sms['smsc']}\n"
            f"Data/czas: {sms['timestamp']} | {sms['encoding']}\n"
            f"{'-' * 75}\n"
            f"TREŚĆ WIADOMOŚCI:\n{sms['text']}\n"
            f"{'-' * 75}\n"
            f"Surowe PDU (HEX): {sms['raw_hex']}\n",
        )


if __name__ == "__main__":
    app = SimCardApp()
    app.mainloop()