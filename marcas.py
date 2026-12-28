"""Mouses sem fio Redragon, VXE/ATK, Attack Shark R11 Ultra e Keychron, direto no receptor.

Só pergunta a bateria, e só aos modelos da lista MODELOS (código USB confirmado em projeto aberto):
nada de adivinhar. Fatos dos protocolos: BatteryHub (docs e testes com aparelhos reais), hid-kysona do
Linux, m913-ctl, HaloBattery e o Launcher da própria Keychron. O código daqui foi escrito do zero.
NÃO TESTADO por nós com aparelho real: os testes usam aparelhos de mentira.

Para acrescentar um modelo que fala um destes protocolos, basta uma linha em MODELOS.
"""
import time

import nucleo
from nucleo import atualiza, espera, some_todos


def _responde(h, serve, segundos=0.6):
    """Lê até chegar uma resposta que sirva. None = ninguém respondeu (dormindo ou desligado)."""
    fim = time.time() + segundos
    while True:
        falta = int((fim - time.time()) * 1000)
        if falta <= 0:
            return None
        r = h.read(64, falta)
        if r and serve(r):
            return r


def _esvazia(h):
    """Descarta o que já estava na fila, para não confundir com a resposta."""
    for _ in range(50):
        if not h.read(64, 1):
            return


# ---------- Compx: 17 bytes, relatório 08, soma de todos os bytes = 0x55 ----------
def _pacote_compx(comando):
    p = bytearray(17)
    p[0], p[1] = 0x08, comando
    p[16] = (0x55 - sum(p[:16])) & 0xFF
    return bytes(p)


def _pergunta_compx(h, comando):
    _esvazia(h)
    h.write(_pacote_compx(comando))
    return _responde(h, lambda r: len(r) >= 17 and r[0] == 0x08 and r[1] == comando and sum(r[:17]) & 0xFF == 0x55)


def compx(h):
    ligado = _pergunta_compx(h, 0x03)               # o mouse está conectado ao receptor?
    if ligado and not ligado[6]:
        return None
    r = _pergunta_compx(h, 0x04)
    return (r[6], r[7] != 0) if r and r[6] <= 100 else None


# ---------- Areson (Redragon M913, M915, M808): pergunta num canal e resposta em outro ----------
def areson(pergunta, resposta):
    for _ in range(2):
        _esvazia(resposta)
        pergunta.send_feature_report(_pacote_compx(0x04))
        r = _responde(resposta, lambda r: len(r) >= 17 and r[0] == 0x09 and r[1] == 0x04, 1.5)
        if r and r[2] == 0 and r[6] <= 10 and sum(r[:17]) & 0xFF == 0x55:
            return r[6] * 10, r[7] != 0             # só informa de 10 em 10%
    return None


# ---------- Evision (Redragon K1NG M999) ----------
_seq = 0


def evision(h):
    global _seq
    _seq = _seq % 0xFFFF + 1
    inicio = [0x04, _seq & 0xFF, _seq >> 8, 0x1A]
    _esvazia(h)
    h.write(bytes(inicio + [0x02]).ljust(32, b"\0"))
    r = _responde(h, lambda r: len(r) >= 10 and list(r[:4]) == inicio and not r[5] and not r[6], 1)
    return (r[8], r[9] in (1, 2)) if r and r[8] <= 100 and r[9] <= 2 else None


# ---------- BitMouse (VXE R1 NK, R1 SE Plus) ----------
def _pergunta_bitmouse(h, comando):
    p = bytearray(64)
    p[0], p[2], p[3], p[5], p[6], p[7] = 0x08, 0x72, 0x02, 0x01, comando, 0x01
    p[1] = sum(p[2:]) & 0xFF
    _esvazia(h)
    h.write(bytes(p))
    r = _responde(h, lambda r: len(r) >= 8 and r[0] == 0x08 and r[1] == 0x72 and r[5] == comando, 0.7)
    return None if r is None or r[2] == 0xFF else r[7]


def bitmouse(h):
    nivel = _pergunta_bitmouse(h, 0x07)
    if nivel is None or not 1 <= nivel <= 100:
        return None
    return nivel, _pergunta_bitmouse(h, 0x0F) == 1


# ---------- Holtek (receptor ATK 8K Nano) ----------
def holtek(h):
    _esvazia(h)
    h.send_feature_report(bytes([0x00, 0x82]).ljust(9, b"\0"))
    r = _responde(h, lambda r: len(r) >= 10 and r[0] == 0x82, 0.7)
    if not r or not r[9] or not 1 <= r[8] & 0x7F <= 100:      # r[9] = 0: nenhum mouse acordado
        return None
    return r[8] & 0x7F, bool(r[8] & 0x80)


# ---------- Keychron ----------
def keychron_1k(h):
    """Receptor 1K dos M1, M2, M3, M6 e M7."""
    h.send_feature_report(bytes([0x51, 0x06]).ljust(16, b"\0"))
    for _ in range(5):
        time.sleep(0.04)
        r = h.get_feature_report(0x51, 1001)
        if len(r) >= 13 and r[0] == 0x51 and r[1] == 0x06:
            if r[2] == 1 and r[4] | r[5] << 8 == 0x3434 and r[11] <= 100:
                return r[11], r[12] == 1
            return None
    return None


def keychron_4k(h):
    """Receptor 4K dos M3, M4 e M6 4K."""
    p = bytearray(64)
    p[0], p[2], p[3] = 0x41, 0x81, 0x01
    p[63] = (0xA1 - sum(p[:63])) & 0xFF
    _esvazia(h)
    h.write(b"\0" + bytes(p))
    r = _responde(h, lambda r: len(r) >= 13 and r[0] == 0x41 and r[3] == 0x01)
    return (r[6], r[5] != 0) if r and 1 <= r[6] <= 100 else None


def _pergunta_ultra(h, canal, comando):
    _esvazia(h)
    h.write(bytes([canal, comando]).ljust(64, b"\0"))
    return _responde(h, lambda r: len(r) >= 21 and r[0] == canal + 1 and r[1] == comando)


def keychron_cabo(h):
    r = _pergunta_ultra(h, 0xB3, 0x06)
    if not r or not 1 <= r[20] & 0x7F <= 100:
        return None
    return r[20] & 0x7F, bool(r[20] & 0x80)


def keychron_ultra(h):
    """Receptores Ultra-Link 8K e Link-KM: primeiro pergunta se há um mouse ligado em alguma das 3 vagas."""
    r = _pergunta_ultra(h, 0xB5, 0x03)
    if not r:
        return None
    for v in (3, 8, 13):
        modelo = r[v + 2] | r[v + 3] << 8
        if r[v] | r[v + 1] << 8 == 0x3434 and r[v + 4] == 1 and modelo not in (0x1260, 0x4004):
            return keychron_cabo(h)                 # (1260 é teclado e 4004 é trackball: falam outra língua)
    return None


# protocolo -> canais (usage page, usage) que ele usa, na ordem dos argumentos. None = qualquer usage.
CANAIS = {compx: [(0xFF02, 2)], areson: [(0xFF02, 2), (0xFF01, 0)], evision: [(0xFF1C, 0x92)],
          bitmouse: [(0xFF05, 1)], holtek: [(0xFF10, 1)], keychron_1k: [(0x8C, None)],
          keychron_4k: [(0xFF0A, 1)], keychron_ultra: [(0xFFC1, 1)], keychron_cabo: [(0xFFC1, 1)]}

# (VID, PID) -> (protocolo, nome, chave, é o cabo?). Cabo e receptor do mesmo mouse têm a mesma chave.
MODELOS = {
    (0x3554, 0xF55D): (compx, "Mouse Redragon", "redragon", False),            # M916 Pro 1K, M913 tri-mode
    (0x3554, 0xF5D5): (compx, "Mouse Redragon", "redragon", False),            # G49
    (0x3554, 0xF55E): (compx, "Mouse Redragon", "redragon", True),
    (0x25A7, 0xFA07): (areson, "Mouse Redragon", "redragon-a", False),         # M915RGB-WL, M808, M913 antigo
    (0x25A7, 0xFA08): (areson, "Mouse Redragon", "redragon-a", False),
    (0x320F, 0x226F): (evision, "Mouse Redragon", "redragon-e", False),        # K1NG M999
    (0x3554, 0xF58A): (compx, "VXE Dragonfly R1", "vxe-r1", False),
    (0x3554, 0xF58C): (compx, "VXE Dragonfly R1", "vxe-r1", True),
    (0x373B, 0x1272): (compx, "VXE Dragonfly R1", "vxe-r1", True),             # R1 Pro
    (0x3554, 0xF58E): (compx, "VXE Dragonfly R1", "vxe-r1b", False),
    (0x3554, 0xF505): (compx, "VXE Dragonfly R1", "vxe-r1-4k", False),         # receptor 4K
    (0x3554, 0xF506): (compx, "VXE Dragonfly R1", "vxe-r1-4k", True),
    (0x373B, 0x1085): (compx, "VXE R1 SE+", "vxe-r1se", False),
    (0x3554, 0xF58F): (compx, "VXE R1 SE+", "vxe-r1se", True),
    (0x373B, 0x103F): (compx, "VXE Mad R", "vxe-madr", True),
    (0x373B, 0x133F): (bitmouse, "VXE R1 SE Plus", "vxe-r1seplus", False),
    (0x373B, 0x1216): (bitmouse, "Mouse VXE NK", "vxe-nk", False),             # R1 NK e irmãos
    (0x373B, 0x124C): (bitmouse, "Mouse VXE NK", "vxe-nk", True),
    (0x373B, 0x1178): (holtek, "Mouse ATK 8K", "atk-8k", False),
    (0x3554, 0xFB44): (compx, "Attack Shark R11 Ultra", "r11", False),
    (0x3554, 0xFB43): (compx, "Attack Shark R11 Ultra", "r11", True),
    (0x3434, 0xD030): (keychron_1k, "Mouse Keychron", "keychron-1k", False),
    (0x3434, 0xD031): (keychron_1k, "Mouse Keychron", "keychron-1k", False),
    (0x3434, 0xD038): (keychron_4k, "Mouse Keychron 4K", "keychron-4k", False),
    (0x3434, 0xD028): (keychron_ultra, "Mouse Keychron 8K", "keychron-8k", False),
    (0x3434, 0xD029): (keychron_ultra, "Mouse Keychron", "keychron-km", False),
    (0x3434, 0xD026): (keychron_ultra, "Mouse Keychron", "keychron-km", False),
    (0x3434, 0xD062): (keychron_cabo, "Mouse Keychron", "keychron-km", True),
}


def canais_de(aparelhos, vid, pid, protocolo):
    """Caminhos dos canais que o protocolo usa neste aparelho, ou None se faltar algum."""
    caminhos = []
    for pagina, uso in CANAIS[protocolo]:
        achado = next((d["path"] for d in aparelhos if (d["vendor_id"], d["product_id"], d["usage_page"])
                       == (vid, pid, pagina) and uso in (None, d["usage"])), None)
        if achado is None:
            return None
        caminhos.append(achado)
    return caminhos


def rodada(aparelhos, abre, fecha):
    """Pergunta a cada aparelho conhecido. Devolve (leituras {chave: (nome, %, carregando, origem)}, presentes)."""
    leituras, presentes = {}, set()
    ligados = {(d["vendor_id"], d["product_id"]) for d in aparelhos} & set(MODELOS)
    for vid, pid in sorted(ligados, key=lambda m: MODELOS[m][3]):       # o cabo por último: vale mais que o receptor
        protocolo, nome, chave, cabo = MODELOS[vid, pid]
        caminhos = canais_de(aparelhos, vid, pid, protocolo)
        if not caminhos:
            continue
        chave = "usb-" + chave
        presentes.add(chave)
        abertos = []
        try:
            for c in caminhos:
                abertos.append(abre(c))
            r = protocolo(*abertos)
            if r:
                leituras[chave] = (nome, r[0], r[1], "cabo USB" if cabo else "receptor 2,4 GHz")
        except Exception:
            nucleo.erro(f"{nome} {vid:04x}:{pid:04x}")
        finally:
            fecha(*abertos)
    return leituras, presentes


def le_marcas():
    from leitores import _abre, _fecha, _lista
    while True:
        presentes = set()
        try:
            leituras, presentes = rodada(_lista(0), _abre, _fecha)
            for chave, (nome, nivel, carregando, origem) in leituras.items():
                atualiza(chave, nome, "mouse", nivel, carregando, origem)
            for chave in presentes - set(leituras):
                nucleo.dorme(chave)              # não respondeu: fica apagado na barra com a última %
        except Exception:
            nucleo.erro("marcas USB")
        some_todos("usb-", presentes)
        if espera(60):
            return
