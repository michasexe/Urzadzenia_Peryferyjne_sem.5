from smartcard.System import readers
from smartcard.util import toHexString, toBytes

GSM7 = (
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)

STATUS_MAP = {
    0x01: "Odebrany (przeczytany)",
    0x03: "Odebrany (nieprzeczytany)",
    0x05: "Wysłany",
    0x07: "Roboczy",
}


def decode_bcd(data, limit=None):
    """Dekoduje numer z formatu Semi-Octet (odwrócony BCD)."""
    out = []
    for b in data:
        for nib in (b & 0x0F, b >> 4):
            if nib <= 9:
                out.append(str(nib))
            elif nib == 0x0A:
                out.append("*")
            elif nib == 0x0B:
                out.append("#")
    return "".join(out)[:limit]


def decode_gsm7(raw, septets, skip=0):
    """Rozpakowuje 7-bitowe znaki GSM-7 z pola TP-UD."""
    vals = []
    for i in range(septets):
        idx, shift = (i * 7) // 8, (i * 7) % 8
        if idx >= len(raw):
            break
        v = (raw[idx] >> shift) & 0x7F
        if shift > 1 and idx + 1 < len(raw):
            v |= (raw[idx + 1] << (8 - shift)) & 0x7F
        vals.append(v)
    return "".join(GSM7[v] if v < len(GSM7) else "?" for v in vals[skip:])


def select_and_read_records(conn, file_id):
    """Przechodzi 3F00 -> 7F10 -> file_id i pobiera wszystkie rekordy pliku Linear Fixed."""
    for fid in ([0x3F, 0x00], [0x7F, 0x10], file_id):
        hdr, sw1, sw2 = conn.transmit([0xA0, 0xA4, 0x00, 0x00, 0x02] + fid)
        if sw1 in (0x9F, 0x61):
            hdr, sw1, sw2 = conn.transmit([0xA0, 0xC0, 0x00, 0x00, sw2])
        if (sw1, sw2) != (0x90, 0x00):
            raise RuntimeError(f"Błąd SELECT {fid[0]:02X}{fid[1]:02X}: SW={sw1:02X} {sw2:02X}")

    file_size = (hdr[2] << 8) | hdr[3]
    rec_len = hdr[14]
    records = []
    for nr in range(1, (file_size // rec_len) + 1):
        rec, sw1, sw2 = conn.transmit([0xA0, 0xB2, nr, 0x04, rec_len])
        if (sw1, sw2) == (0x90, 0x00):
            records.append((nr, rec))
    return records


def show_contacts(conn):
    print("\n--- KSIĄŻKA TELEFONICZNA (EF_ADN / 6F3A) ---")
    for nr, rec in select_and_read_records(conn, [0x6F, 0x3A]):
        bcd_len = rec[-14]
        if bcd_len in (0x00, 0xFF):
            continue  # Pusty wpis
        ton = rec[-13]
        num = ("+" if (ton & 0x70) == 0x10 else "") + decode_bcd(rec[-12 : -12 + bcd_len - 1])
        alpha = rec[:-14]
        if alpha and alpha[0] == 0x80:
            name = bytes(b for b in alpha[1:] if b != 0xFF).decode("utf-16-be", errors="replace").strip()
        else:
            name = "".join(GSM7[b] if b < len(GSM7) else "" for b in alpha if b != 0xFF).strip()
        print(f"[{nr:02d}] {name or '(brak nazwy)'}: {num}")


def show_sms(conn):
    print("\n--- WIADOMOŚCI SMS (EF_SMS / 6F3C) ---")
    for nr, rec in select_and_read_records(conn, [0x6F, 0x3C]):
        status = rec[0]
        if (status & 0x01) == 0:
            continue  # Wolny rekord

        smsc_len = rec[1]
        smsc = ("+" if (rec[2] & 0x70) == 0x10 else "") + decode_bcd(rec[3 : 2 + smsc_len]) if smsc_len else "Brak"
        idx = 2 + smsc_len

        pdu_type = rec[idx]
        mti, udhi = pdu_type & 0x03, bool(pdu_type & 0x40)
        idx += 2 if mti == 1 else 1  # Dla SMS-SUBMIT (mti=1) pomijamy bajt TP-MR

        addr_digits, addr_ton = rec[idx], rec[idx + 1]
        addr_bytes = (addr_digits + 1) // 2
        addr_raw = rec[idx + 2 : idx + 2 + addr_bytes]
        idx += 2 + addr_bytes

        if (addr_ton & 0x70) == 0x50:
            phone = decode_gsm7(addr_raw, (addr_digits * 4) // 7)
        else:
            phone = ("+" if (addr_ton & 0x70) == 0x10 else "") + decode_bcd(addr_raw, addr_digits)

        pid, dcs = rec[idx], rec[idx + 1]
        idx += 2

        if mti == 0:  # SMS-DELIVER: 7 bajtów znacznika czasu SCTS
            t = [f"{b & 0xF}{b >> 4}" for b in rec[idx : idx + 6]]
            timestamp = f"20{t[0]}-{t[1]}-{t[2]} {t[3]}:{t[4]}:{t[5]}"
            idx += 7
        else:  # SMS-SUBMIT: pomijamy pole ważności (VPF)
            vpf = (pdu_type >> 3) & 0x03
            idx += 1 if vpf == 2 else (7 if vpf in (1, 3) else 0)
            timestamp = "Wysłany (brak SCTS)"

        udl, ud = rec[idx], rec[idx + 1 :]
        is_ucs2 = ((dcs & 0x0C) == 0x08) or ((dcs & 0xF0) == 0xE0)
        enc_name = "UCS-2" if is_ucs2 else "GSM-7"

        if is_ucs2:
            off = (1 + ud[0]) if (udhi and ud) else 0
            text = bytes(ud[off:udl]).decode("utf-16-be", errors="replace")
        else:
            skip = (((ud[0] + 1) * 8 + 6) // 7) if (udhi and ud) else 0
            text = decode_gsm7(ud, udl, skip=skip)

        print(f"\n[Rekord #{nr}] {STATUS_MAP.get(status, hex(status))} | Typ PDU: {'DELIVER' if mti == 0 else 'SUBMIT'}")
        print(f"  Numer: {phone} | SMSC: {smsc} | Data: {timestamp}")
        print(f"  Kodowanie: {enc_name} (DCS=0x{dcs:02X}, PID=0x{pid:02X})")
        print(f"  Treść: {text}")


def main():
    # 2a) Wyświetlenie nazw podłączonych czytników
    rdrs = readers()
    if not rdrs:
        print("Nie wykryto żadnego czytnika PC/SC.")
        return

    print("Wykryte czytniki:")
    for i, r in enumerate(rdrs):
        print(f"  [{i}] {r}")

    # 2b) Wybór czytnika
    choice = int(input("\nWybierz numer czytnika: ")) if len(rdrs) > 1 else 0
    conn = rdrs[choice].createConnection()
    conn.connect()
    print(f"Połączono z: {rdrs[choice]}")
    print(f"ATR karty:   {toHexString(conn.getATR())}")

    while True:
        print("\n=== MENU ===")
        print("1. Wyślij komendę APDU (HEX -> HEX + ASCII)")
        print("2. Odczytaj książkę telefoniczną (6F3A)")
        print("3. Odczytaj wiadomości SMS (6F3C)")
        print("4. Zweryfikuj PIN1 (jeśli wymagany)")
        print("0. Wyjście")
        op = input("Wybór: ").strip()

        try:
            if op == "1":
                # 2c) Ręczne APDU w HEX -> odpowiedź HEX i znakowo
                apdu = toBytes(input("Podaj komendę APDU (HEX): "))
                data, sw1, sw2 = conn.transmit(apdu)
                ascii_str = "".join(chr(b) if 32 <= b <= 126 else "." for b in data)
                print(f"  Dane (HEX):   {toHexString(data) if data else '(brak)'}")
                print(f"  Dane (ASCII): {ascii_str if data else '(brak)'}")
                print(f"  Status SW:    {sw1:02X} {sw2:02X}")
            elif op == "2":
                # 2d) Książka telefoniczna
                show_contacts(conn)
            elif op == "3":
                # 2e) Lista SMS-ów z danymi technicznymi i treścią
                show_sms(conn)
            elif op == "4":
                pin = input("Podaj PIN1 (4-8 cyfr): ").strip()
                pin_bytes = [ord(c) for c in pin] + [0xFF] * (8 - len(pin))
                _, sw1, sw2 = conn.transmit([0xA0, 0x20, 0x00, 0x01, 0x08] + pin_bytes)
                print(f"  Status PIN: {sw1:02X} {sw2:02X}")
            elif op == "0":
                break
        except Exception as e:
            print(f"Błąd: {e}")

    conn.disconnect()


if __name__ == "__main__":
    main()