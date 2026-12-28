"""Estado compartilhado: periféricos lidos, configuração, histórico e previsão de duração."""
import copy
import json
import os
import sys
import threading
import time
import traceback

APP = "Bateria dos Periféricos"
VERSAO = "1.4.0"
ORDEM_TIPO = {"headset": 0, "mouse": 1, "teclado": 2, "controle": 3, "bluetooth": 4}
REPO = "seguundo/bateria-perifericos"          # onde procurar versão nova (troque se fizer um fork)
PASTA_DADOS = os.path.join(os.environ.get("APPDATA", "."), "BateriaPerifericos")
CONFIG = os.path.join(PASTA_DADOS, "config.json")
HISTORICO = os.path.join(PASTA_DADOS, "historico.json")

PADRAO = {
    "monitores": "todos",        # "todos" ou "principal"
    "tamanho": 1.0,              # 0.85 pequeno, 1.0 normal, 1.2 grande
    "estilo": "numero",          # "numero", "pilha" (pilha + número) ou "compacto" (só a pilha)
    "mostrar_ate": 100,          # só mostra periféricos com bateria <= isto (100 = sempre)
    "alerta": 15,                # % de bateria fraca (número vermelho + aviso)
    "aviso_fraca": True,
    "aviso_cheio": True,         # avisa quando terminar de carregar
    "cheio_em": 100,             # % em que esse aviso sai (80, por exemplo, poupa a bateria)
    "aviso_noite": True,         # "carregue antes de parar": avisa se não aguenta o uso de amanhã
    "hora_noite": 22,            # a partir de que hora esse aviso aparece
    "som_critico": True,         # som quando a bateria está acabando (ajuda em tela cheia)
    "noite_avisada": {},         # chave -> dia em que o aviso da noite já saiu
    "procurar_versao": True,
    "ocultos": [],               # chaves dos periféricos escondidos
    "ordem": [],                 # chaves na ordem escolhida
    "margens": {},               # barra -> distância até a borda direita
    "conhecidos": {},            # chave -> {nome, tipo}: todos os periféricos já vistos
}

trava = threading.RLock()
_trava_disco = threading.Lock()     # só uma gravação por vez (relógio, Ajustes e aviso de versão salvam)
estado = {}            # chave -> dict(nome, tipo, nivel, carregando, visto, origem)
parar = threading.Event()
_cfg = None
_cfg_sujo = False
_hist = None
_hist_sujo = False


# ---------- configuração ----------
def _le_json(caminho, padrao):
    """Lê um JSON do tipo esperado. Se estiver corrompido, guarda uma cópia (.corrompido) em vez de apagar."""
    try:
        for tentativa in range(10):
            try:
                with open(caminho, encoding="utf-8") as f:
                    dados = json.load(f)
                break
            except PermissionError:            # antivírus ou backup segurando o arquivo: não é corrompido, espera
                if tentativa == 9:
                    raise
                time.sleep(0.2)
        if isinstance(dados, type(padrao)):
            return dados
        raise ValueError("tipo inesperado")
    except FileNotFoundError:
        return padrao
    except Exception:
        try:
            os.replace(caminho, caminho + ".corrompido")
        except OSError:
            pass
        return padrao


def _grava_json(caminho, dados):
    """Grava com segurança (arquivo temporário + troca). Devolve True se deu certo."""
    try:
        os.makedirs(PASTA_DADOS, exist_ok=True)
        tmp = caminho + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dados, f, ensure_ascii=False)
        os.replace(tmp, caminho)
        return True
    except Exception:
        return False


def _carrega():
    global _cfg
    if _cfg is None:
        _cfg = _le_json(CONFIG, {})
        if "margem_direita" in _cfg:                       # versão 1.0 guardava uma margem só
            _cfg.setdefault("margens", {})["principal"] = _cfg.pop("margem_direita")
    return _cfg


def config():
    """Cópia da configuração atual (com os valores padrão preenchidos). Pode ser alterada à vontade."""
    with trava:
        lido = {k: v for k, v in _carrega().items() if k not in PADRAO or _mesmo_tipo(v, PADRAO[k])}
        return copy.deepcopy({**PADRAO, **lido})


def _mesmo_tipo(valor, padrao):
    """Valor estragado no config.json (texto no lugar de número...) é ignorado e vale o padrão."""
    if isinstance(padrao, (int, float)) and not isinstance(padrao, bool):
        return isinstance(valor, (int, float)) and not isinstance(valor, bool)
    return isinstance(valor, type(padrao))


def _le_historico():
    """Histórico do disco, sem pontos estragados."""
    def bom(p):
        return isinstance(p, list) and len(p) == 3 and all(isinstance(n, (int, float)) for n in p)
    return {k: [p for p in v if bom(p)] for k, v in _le_json(HISTORICO, {}).items() if isinstance(v, list)}


def muda_config(**valores):
    global _cfg_sujo
    with trava:
        _carrega().update(valores)
        _cfg_sujo = True
    salva()


def salva():
    """Grava no disco o que mudou (config e histórico). Se a gravação falhar, tenta de novo na próxima."""
    global _cfg_sujo, _hist_sujo
    with _trava_disco:
        with trava:
            cfg = copy.deepcopy(_cfg) if _cfg_sujo and _cfg is not None else None
            hist = copy.deepcopy(_hist) if _hist_sujo and _hist is not None else None
            _cfg_sujo = _hist_sujo = False
        falhou_cfg = cfg is not None and not _grava_json(CONFIG, cfg)
        falhou_hist = hist is not None and not _grava_json(HISTORICO, hist)
        if falhou_cfg or falhou_hist:
            with trava:
                _cfg_sujo = _cfg_sujo or falhou_cfg
                _hist_sujo = _hist_sujo or falhou_hist


# ---------- leituras ----------
SONECA = 30 * 60      # aparelho dormindo continua na barra (apagado) por este tempo


def atualiza(chave, nome, tipo, nivel, carregando=False, origem="", aproximado=False):
    """Os leitores chamam isto a cada leitura. tipo: headset, mouse, teclado, controle ou bluetooth.
    aproximado: o aparelho não informa a % certa agora (ex.: Corsair Void na tomada)."""
    global _cfg_sujo
    nivel = max(0, min(100, int(nivel)))
    with trava:
        estado[chave] = dict(nome=nome, tipo=tipo, nivel=nivel, carregando=bool(carregando),
                             visto=time.time(), origem=origem, aproximado=bool(aproximado))
        conhecidos = _carrega().setdefault("conhecidos", {})
        if conhecidos.get(chave) != {"nome": nome, "tipo": tipo}:
            conhecidos[chave] = {"nome": nome, "tipo": tipo}
            _cfg_sujo = True
        _registra(chave, nivel, bool(carregando))


def esquece(chave):
    """Tira um periférico da lista dos Ajustes (e do histórico). Se ele voltar a ligar, aparece de novo."""
    global _cfg_sujo, _hist_sujo
    global _hist
    with trava:
        if _hist is None:                       # ainda não leu o histórico: lê agora para apagar de verdade
            _hist = _le_historico()
        cfg = _carrega()
        cfg.get("conhecidos", {}).pop(chave, None)
        for lista in ("ordem", "ocultos"):
            if chave in cfg.get(lista, []):
                cfg[lista] = [k for k in cfg[lista] if k != chave]
        if _hist and _hist.pop(chave, None) is not None:
            _hist_sujo = True
        _cfg_sujo = True
    salva()


def migra(antiga, nova, conserta=None):
    """O mesmo aparelho passou a ser lido por outro leitor: leva junto histórico, ordem e "escondido"."""
    global _cfg_sujo, _hist, _hist_sujo
    with trava:
        cfg = _carrega()
        if _hist is None:
            _hist = _le_historico()
        if antiga not in cfg.get("conhecidos", {}) and antiga not in _hist:
            return
        cfg.get("conhecidos", {}).pop(antiga, None)
        for lista in ("ordem", "ocultos"):
            if antiga in cfg.get(lista, []):
                cfg[lista] = [nova if k == antiga else k for k in cfg[lista] if k != nova]
        avisada = cfg.get("noite_avisada", {}).pop(antiga, None)
        if avisada:
            cfg["noite_avisada"].setdefault(nova, avisada)
        velhos = _hist.pop(antiga, [])
        if conserta:
            velhos = conserta(velhos)
        _hist[nova] = sorted(velhos + _hist.get(nova, []), key=lambda p: p[0])
        estado.pop(antiga, None)
        _cfg_sujo = _hist_sujo = True
    salva()


def dorme(chave):
    """O aparelho parou de mandar leituras (dormindo ou desligado): guarda a última % por um tempo."""
    with trava:
        v = estado.get(chave)
        if v and not v.get("dormindo"):
            v.update(dormindo=True, dormiu=time.time())


def some(chave):
    """O periférico desligou ou sumiu."""
    with trava:
        estado.pop(chave, None)


def some_todos(prefixo, menos=()):
    with trava:
        for k in [k for k in estado if k.startswith(prefixo) and k not in menos]:
            estado.pop(k, None)


def expira(segundos):
    """Tira da barra leituras velhas (leitor travado ou aparelho que sumiu sem avisar)."""
    agora = time.time()
    with trava:
        for k, v in list(estado.items()):
            velho = agora - v["dormiu"] > SONECA if v.get("dormindo") else agora - v["visto"] > segundos
            if velho:
                estado.pop(k, None)


_erros_vistos = set()


def erro(onde):
    """Anota no erros.log (uma vez por erro diferente) o erro que acabou de acontecer num leitor."""
    tipo, valor, _ = sys.exc_info()
    assinatura = (onde, type(valor).__name__, str(valor))
    if assinatura in _erros_vistos or sys.stderr is None:
        return
    _erros_vistos.add(assinatura)
    try:
        sys.stderr.write(f"\n[{time.strftime('%d/%m/%Y %H:%M:%S')}] erro em {onde}:\n{traceback.format_exc()}")
    except Exception:
        pass


def espera(segundos):
    """Dorme, mas acorda na hora se o programa for fechado. Devolve True se é para parar."""
    return parar.wait(segundos)


class DetectaCarga:
    """Deduz que está carregando quando o aparelho não informa (ex.: Corsair pelo iCUE).

    A % de alguns headsets oscila até ±7 entre uma leitura e outra, por isso compara a mediana
    das últimas leituras com a menor mediana recente: só uma subida firme conta.
    """
    JANELA = 40 * 60      # quanto tempo para trás é comparado
    SUBIDA = 8            # pontos de subida (na mediana) para considerar que está carregando
    QUEDA = 5             # pontos de queda desde o pico para considerar que saiu da tomada
    PARADO = 25 * 60      # sem subir por este tempo (abaixo de 95%) = não está mais carregando
    LACUNA = 3 * 60       # sumiu por mais que isto: começa do zero

    def __init__(self):
        self.leituras = []        # (hora, %)
        self.medianas = []        # (hora, mediana das últimas 5)
        self.carregando = False
        self.pico = self.hora_pico = 0

    def le(self, nivel, agora=None):
        agora = time.time() if agora is None else agora
        if self.leituras and agora - self.leituras[-1][0] > self.LACUNA:
            self.__init__()
        self.leituras = self.leituras[-4:] + [(agora, nivel)]
        if len(self.leituras) < 5:
            return self.carregando
        mediana = sorted(n for _, n in self.leituras)[2]
        self.medianas = [(t, m) for t, m in self.medianas if agora - t <= self.JANELA] + [(agora, mediana)]
        if not self.carregando:
            if mediana - min(m for _, m in self.medianas) >= self.SUBIDA:
                self.carregando, self.pico, self.hora_pico = True, mediana, agora
        else:
            if mediana > self.pico:
                self.pico, self.hora_pico = mediana, agora
            if self.pico - mediana >= self.QUEDA or (self.pico < 95 and agora - self.hora_pico > self.PARADO):
                self.carregando = False
                self.medianas = [(agora, mediana)]
        return self.carregando


INFLADO = 54          # o Corsair Void na tomada informa uns 54 pontos a mais que o real (até o teto de 100)


class FiltroVoid:
    """Transforma as leituras cruas do Corsair Void em (%, carregando, aproximado).

    Na bateria: mediana das últimas 5, porque a % oscila até ±7 de uma leitura para outra.
    Na tomada: a % vem inflada; desconta o excesso e nunca mostra menos do que tinha antes de carregar.
    """
    ASSENTA = 10      # segundos depois de sair da tomada em que a leitura ainda não vale

    def __init__(self):
        self.leituras, self.ultimo, self.na_tomada, self.saiu = [], None, False, None

    def le(self, cru, status, agora=None):
        """status do receptor: 1 normal, 2 baixa, 3 crítica, 4 carga completa, 5 carregando."""
        agora = time.time() if agora is None else agora
        if status in (4, 5):
            self.leituras, self.na_tomada, self.saiu = [], True, None
            if status == 4:
                self.ultimo = 100
                return 100, True, False
            self.ultimo = min(99, max(self.ultimo or 0, cru - INFLADO))
            return self.ultimo, True, True
        if self.na_tomada:
            self.na_tomada, self.saiu = False, agora
        if self.saiu is not None:
            if agora - self.saiu < self.ASSENTA:
                return self.ultimo, False, True
            self.saiu = None
        self.leituras = self.leituras[-4:] + [cru]
        self.ultimo = sorted(self.leituras)[len(self.leituras) // 2]
        return self.ultimo, False, False


def conserta_void(pontos):
    """Limpa o histórico gravado pelo iCUE até a versão 1.3.1: trechos na tomada tinham a % inflada
    e quase sempre estavam marcados como "na bateria" (subida de 25+ pontos em poucos minutos)."""
    saida, na_tomada = [], False
    for i, (t, n, _) in enumerate(pontos):
        if i:
            ta, na, _ = pontos[i - 1]
            perto = t - ta <= 15 * 60
            if not na_tomada and perto and n - na >= 25:
                na_tomada = True
            elif na_tomada and (not perto or na - n >= 15):
                na_tomada = False
        if na_tomada:
            antes = saida[-1][1] if saida else 0
            saida.append([t, min(99, max(antes, n - INFLADO)), 1])
        else:
            saida.append([t, n, 0])
    return saida


def instantaneo():
    with trava:
        return {k: dict(v) for k, v in estado.items()}


# ---------- histórico e previsão ----------
DIAS_HISTORICO = 30


def _registra(chave, nivel, carregando):
    global _hist, _hist_sujo
    if _hist is None:
        _hist = _le_historico()
    pontos = _hist.setdefault(chave, [])
    agora = int(time.time())
    if pontos:
        t, n, c = pontos[-1]
        if n == nivel and bool(c) == carregando and agora - t < 600:   # igual e recente: não repete
            return
    pontos.append([agora, nivel, 1 if carregando else 0])
    limite = agora - DIAS_HISTORICO * 86400
    while pontos and pontos[0][0] < limite:
        pontos.pop(0)
    _hist_sujo = True


LACUNA = 30 * 60      # mais de 30 min sem ponto = programa fechado / PC desligado: não conta esse tempo


def ritmo(pontos, carregando):
    """% por hora de uso, somando todos os trechos do histórico (todas as cargas, não só a atual).

    Corta o histórico em trechos: na troca carregando/na bateria, quando a % anda no sentido
    contrário (outra carga) e nas lacunas em que o programa estava fechado. Devolve (ritmo, horas)
    ou (None, horas) se ainda há pouco dado.
    """
    sinal = 1 if carregando else -1
    trechos, atual = [], []
    # queda de 20+ pontos de uma vez é leitura errada, a não ser em aparelho que só informa poucos degraus
    degraus = len({p[1] for p in pontos}) <= 8
    for p in pontos:
        if bool(p[2]) != carregando:
            atual and trechos.append(atual)
            atual = []
            continue
        if atual:
            dt = p[0] - atual[-1][0]
            salto = (p[1] - atual[-1][1]) * -sinal        # andou no sentido contrário
            if dt > LACUNA or salto >= 8 or (salto <= -20 and not degraus):                 # PC desligado ou outra carga
                trechos.append(atual)
                atual = []
        atual.append(p)
    atual and trechos.append(atual)

    variacao, horas = 0.0, 0.0          # variacao = quanto a % andou no total (em pontos percentuais)
    for t in trechos:
        dur = (t[-1][0] - t[0][0]) / 3600
        if len(t) < 3 or dur < 1 / 6:
            continue
        # tendência (mínimos quadrados): as oscilações de ±2–4% que alguns aparelhos têm se anulam
        xs = [(p[0] - t[0][0]) / 3600 for p in t]
        ys = [p[1] for p in t]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        den = sum((x - mx) ** 2 for x in xs)
        if not den:
            continue
        inclinacao = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den * sinal
        if inclinacao <= 0:
            continue
        variacao += inclinacao * dur
        horas += dur
    minimo_h = 0.25 if carregando else 1
    if horas >= minimo_h and variacao >= 3:
        return variacao / horas, horas
    return None, horas


def previsao(chave):
    """Texto como 'Restam ≈ 2 dias de uso' ou 'Cheio em ≈ 40 min', ou None se ainda não dá para prever.

    Usa o ritmo médio aprendido em todo o histórico (até 30 dias), então a previsão continua
    valendo depois de recarregar o periférico ou reiniciar o PC.
    """
    with trava:
        pontos = list((_hist or {}).get(chave, []))
        atual = estado.get(chave)
    if not atual or len(pontos) < 2 or atual.get("aproximado"):
        return None
    if carga_sem_nivel(chave):
        return None
    carregando = atual["carregando"]
    if (carregando and atual["nivel"] >= 100) or (not carregando and atual["nivel"] <= 0):
        return None
    por_hora, _ = ritmo(pontos, carregando)
    if not por_hora:
        return None
    if carregando:
        return f"Cheio em ≈ {_duracao((100 - atual['nivel']) / por_hora)}"
    falta = atual["nivel"] / por_hora
    por_dia = horas_por_dia(pontos)
    if not por_dia:
        return f"Restam ≈ {_duracao(falta)} de uso"
    texto = f"{round(falta)} h" if falta >= 36 else _duracao(falta)
    dias = round(falta / por_dia)
    extra = f" (uns {dias} dias)" if dias >= 2 else ""
    return f"Restam ≈ {texto} de uso{extra}"


def carga_sem_nivel(chave):
    """Está carregando, mas o aparelho não informa a % durante a carga (Corsair Void) ou a deixa
    parada há 15 min ou mais (Attack Shark X11)?"""
    with trava:
        v = dict(estado.get(chave) or {})
        pontos = list((_hist or {}).get(chave, []))
    if not v or not v["carregando"] or v["nivel"] >= 100:
        return False
    if v.get("aproximado"):
        return True
    inicio = None
    for t, n, c in reversed(pontos):
        if not c or n != v["nivel"]:
            break
        inicio = t
    return inicio is not None and time.time() - inicio >= 15 * 60


def horas_por_dia(pontos, agora=None):
    """Quantas horas por dia o aparelho costuma ser usado (média dos dias completos com uso).
    Devolve None com menos de 3 dias de dados."""
    hoje = time.localtime(agora)[:3]
    dias = {}
    for a, b in zip(pontos, pontos[1:]):
        dt = b[0] - a[0]
        dia = time.localtime(a[0])[:3]
        if not a[2] and not b[2] and 0 < dt <= LACUNA and dia != hoje:
            dias[dia] = dias.get(dia, 0) + dt / 3600
    usados = [h for h in dias.values() if h >= 0.5]
    return sum(usados) / len(usados) if len(usados) >= 3 else None


def historico(chave):
    with trava:
        return list((_hist or {}).get(chave, []))


def ultima_recarga(pontos):
    """(hora, %) em que terminou a recarga mais recente do histórico, ou None."""
    fim = None
    for a, b in zip(pontos, pontos[1:]):
        if b[2]:
            fim = (b[0], b[1])
        elif a[2] and b[1] > a[1]:            # saiu da tomada: agora sim o aparelho diz a % certa
            fim = (b[0], b[1])
        elif b[1] - a[1] >= 12:               # subiu de uma vez: carregou com o programa sem ver
            fim = (b[0], b[1])
    if fim is None and pontos and pontos[-1][2]:
        fim = (pontos[-1][0], pontos[-1][1])
    return fim


# ---------- aviso "carregue antes de parar" ----------
DURA_NOITE = 4        # o aviso vale da hora escolhida até 4 h depois


def dia_da_noite(hora, agora=None):
    """Se estamos no horário do aviso, devolve a data em que esse horário começou; senão None."""
    agora = time.time() if agora is None else agora
    passou = (time.localtime(agora).tm_hour - hora) % 24
    if passou >= DURA_NOITE:
        return None
    return time.strftime("%Y-%m-%d", time.localtime(agora - passou * 3600))


def nao_aguenta_amanha(chave, alerta):
    """Texto do aviso se a bateria não deve durar o uso de amanhã (com 20% de folga), senão None.
    Sem ritmo aprendido ainda, usa a % (até 10 pontos acima do alerta de bateria fraca)."""
    with trava:
        v = dict(estado.get(chave) or {})
    if not v or v["carregando"]:
        return None
    pontos = historico(chave)
    por_hora = ritmo(pontos, False)[0] if len(pontos) >= 2 else None
    if not por_hora:
        return f"{v['nome']} está com {v['nivel']}%." if v["nivel"] <= alerta + 10 else None
    resta = v["nivel"] / por_hora
    por_dia = horas_por_dia(pontos) or 8
    if resta >= por_dia * 1.2:
        return None
    return f"{v['nome']}: {v['nivel']}%, cerca de {_duracao(resta)} de uso."


def _duracao(horas):
    minutos = max(5, round(horas * 60 / 5) * 5)
    if minutos < 60:
        return f"{minutos} min"
    if horas < 36:
        return f"{round(horas)} h"
    return f"{round(horas / 24)} dias"
