"""Estado compartilhado: periféricos lidos, configuração, histórico e previsão de duração."""
import copy
import json
import os
import sys
import threading
import time
import traceback

APP = "Bateria dos Periféricos"
VERSAO = "1.5.1"
ORDEM_TIPO = {"headset": 0, "mouse": 1, "teclado": 2, "controle": 3, "bluetooth": 4}
REPO = "seguundo/bateria-perifericos"          # onde procurar versão nova (troque se fizer um fork)
PASTA_DADOS = os.path.join(os.environ.get("APPDATA", "."), "BateriaPerifericos")
CONFIG = os.path.join(PASTA_DADOS, "config.json")
HISTORICO = os.path.join(PASTA_DADOS, "historico.json")
SAUDE = os.path.join(PASTA_DADOS, "saude.json")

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
    "aviso_conexao": True,       # avisa quando um periférico liga ou desliga
    "aviso_saude": True,         # avisa quando a carga passou a durar bem menos
    "saude_avisada": {},         # chave -> dia do último aviso de saúde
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
_saude = None
_saude_suja = False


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
    global _cfg_sujo, _hist_sujo, _saude_suja
    with _trava_disco:
        with trava:
            cfg = copy.deepcopy(_cfg) if _cfg_sujo and _cfg is not None else None
            hist = copy.deepcopy(_hist) if _hist_sujo and _hist is not None else None
            saude_ = copy.deepcopy(_saude) if _saude_suja and _saude is not None else None
            _cfg_sujo = _hist_sujo = _saude_suja = False
        falhou_cfg = cfg is not None and not _grava_json(CONFIG, cfg)
        falhou_hist = hist is not None and not _grava_json(HISTORICO, hist)
        falhou_saude = saude_ is not None and not _grava_json(SAUDE, saude_)
        if falhou_cfg or falhou_hist or falhou_saude:
            with trava:
                _saude_suja = _saude_suja or falhou_saude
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
    global _cfg_sujo, _hist_sujo, _saude_suja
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
        if _dados_saude().pop(chave, None) is not None:
            _saude_suja = True
        _cfg_sujo = True
    salva()


def migra(antiga, nova, conserta=None):
    """O mesmo aparelho passou a ser lido por outro leitor: leva junto histórico, ordem e "escondido"."""
    global _cfg_sujo, _hist, _hist_sujo, _saude_suja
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
        dias = _dados_saude().pop(antiga, None)
        if dias:
            _saude[nova] = {**dias, **_saude.get(nova, {})}
            _saude_suja = True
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
    variacao, horas = 0.0, 0.0          # variacao = quanto a % andou no total (em pontos percentuais)
    for t in _trechos(pontos, carregando):
        medida = _tendencia(t)
        if not medida or medida[0] * sinal <= 0:
            continue
        variacao += medida[0] * sinal * medida[1]
        horas += medida[1]
    minimo_h = 0.25 if carregando else 1
    if horas >= minimo_h and variacao >= 3:
        return variacao / horas, horas
    return None, horas


def _trechos(pontos, carregando):
    """Pedaços contínuos do histórico, só carregando ou só na bateria."""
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
            if dt > LACUNA or salto >= 8 or (salto <= -20 and not degraus):      # PC desligado ou outra carga
                trechos.append(atual)
                atual = []
        atual.append(p)
    atual and trechos.append(atual)

    return trechos


def _tendencia(t):
    """(% por hora, horas) de um trecho pela tendência (mínimos quadrados): as oscilações de ±2–4% que
    alguns aparelhos têm se anulam. None se o trecho é curto demais."""
    dur = (t[-1][0] - t[0][0]) / 3600
    if len(t) < 3 or dur < 1 / 6:
        return None
    xs = [(p[0] - t[0][0]) / 3600 for p in t]
    ys = [p[1] for p in t]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    if not den:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den, dur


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


# ---------- saúde da bateria ----------
# O histórico detalhado só guarda 30 dias. Aqui fica um resumo por dia (horas de uso e pontos gastos),
# leve o bastante para guardar anos: é o que permite comparar a duração de hoje com a de meses atrás.
ANOS_SAUDE = 3
JANELA_SAUDE = 30          # dias de uso em cada ponta da comparação
ESPERA_SAUDE = 90          # dias desde o primeiro registro para poder comparar
QUEDA_SAUDE = 0.25         # durando 25% menos = avisa (menos que isso pode ser só o jeito de usar)


def _dados_saude():
    global _saude
    if _saude is None:
        _saude = {k: {d: g for d, g in v.items() if isinstance(g, list) and len(g) == 2}
                  for k, v in _le_json(SAUDE, {}).items() if isinstance(v, dict)}
    return _saude


def _dia(hora):
    return time.strftime("%Y-%m-%d", time.localtime(hora))


def _mais_dias(dia, n):
    t = time.strptime(dia, "%Y-%m-%d")
    return time.strftime("%Y-%m-%d", time.localtime(time.mktime((t[0], t[1], t[2] + n, 12, 0, 0, 0, 0, -1))))


def gasto_por_dia(pontos):
    """{dia: [horas na bateria, pontos percentuais gastos]}."""
    dias = {}
    for t in _trechos(pontos, False):
        por_dia = {}
        for p in t:
            por_dia.setdefault(_dia(p[0]), []).append(p)
        for dia, pedaco in por_dia.items():
            medida = _tendencia(pedaco)
            if medida:
                total = dias.setdefault(dia, [0.0, 0.0])
                total[0] += medida[1]
                total[1] -= medida[0] * medida[1]
    return {d: [round(h, 2), round(max(0, g), 2)] for d, (h, g) in dias.items()}


def resume_saude(agora=None):
    """Guarda o resumo dos dias já terminados. Roda ao abrir e de hora em hora."""
    global _hist, _saude_suja
    hoje = _dia(agora or time.time())
    limite = _mais_dias(hoje, -365 * ANOS_SAUDE)
    with trava:
        if _hist is None:
            _hist = _le_historico()
        hist = {k: list(v) for k, v in _hist.items()}
        guardado = _dados_saude()
    novos = {k: gasto_por_dia(v) for k, v in hist.items()}
    with trava:
        for chave, dias in novos.items():
            if chave not in _hist:                       # esquecido enquanto calculava
                continue
            alvo = guardado.setdefault(chave, {})
            for dia, g in dias.items():
                # o dia mais antigo do histórico vai sendo cortado aos poucos: fica o registro mais completo
                if dia < hoje and g[0] > alvo.get(dia, [0])[0]:
                    alvo[dia] = g
                    _saude_suja = True
            for dia in [d for d in alvo if d < limite]:
                del alvo[dia]
                _saude_suja = True


def _dura(dias, de, ate, minimo=40):
    """Horas que uma carga cheia dura, pelo uso entre duas datas (sem a última). None = pouco dado."""
    usados = [g for d, g in dias.items() if de <= d < ate]
    horas, gasto = sum(g[0] for g in usados), sum(g[1] for g in usados)
    return 100 * horas / gasto if gasto >= minimo and horas >= 5 else None


def saude(chave, agora=None):
    """dict(dura, antes, quando, queda, compara_em, meses) ou None se não há registro nenhum.

    dura = horas de uso com a carga cheia hoje; antes = nos primeiros 30 dias registrados;
    queda = 0.3 quando dura 30% menos; meses = [("2026-12", horas)], até 6."""
    with trava:
        dias = dict(_dados_saude().get(chave, {}))
    if not dias:
        return None
    hoje = _dia(agora or time.time())
    inicio = min(dias)
    dura = _dura(dias, _mais_dias(hoje, -JANELA_SAUDE), hoje) or _dura(dias, _mais_dias(hoje, -2 * JANELA_SAUDE), hoje)
    compara_em = _mais_dias(inicio, ESPERA_SAUDE)
    antes = _dura(dias, inicio, _mais_dias(inicio, JANELA_SAUDE), 80) if hoje >= compara_em else None
    meses = [(m, _dura(dias, m, m + "-99")) for m in sorted({d[:7] for d in dias})]
    return dict(dura=dura, antes=antes, quando=inicio, compara_em=compara_em,
                queda=1 - dura / antes if dura and antes else None, meses=[m for m in meses if m[1]][-6:])


MESES = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
         "novembro", "dezembro")


def texto_saude(s):
    """(frase, "bom" | "ruim" | "neutro") para o relatório."""
    if not s or not s["dura"]:
        return "Ainda juntando dados de uso", "neutro"
    if s["queda"] is None:
        d = s["compara_em"]
        return f"Comparação a partir de {d[8:10]}/{d[5:7]}/{d[:4]}", "neutro"
    mes = f"{MESES[int(s['quando'][5:7]) - 1]} de {s['quando'][:4]}"
    if s["queda"] >= QUEDA_SAUDE:
        return f"Dura {round(s['queda'] * 100)}% menos que em {mes}: bateria gastando", "ruim"
    if s["queda"] >= 0.1:
        return f"Dura {round(s['queda'] * 100)}% menos que em {mes}", "neutro"
    return f"Boa: dura o mesmo que em {mes}" if s["queda"] > -0.1 else f"Boa: dura mais que em {mes}", "bom"


# ---------- ligou / desligou ----------
class Conexoes:
    """Descobre quem ligou e quem desligou, sem alarme falso: ignora o começo do programa, a volta do PC
    da suspensão, quedas de poucos segundos e aparelhos que só dormiram."""
    COMECO = 90        # segundos de silêncio ao abrir ou quando o PC acorda
    SUMIU = 20         # segundos fora para valer como desligado

    def __init__(self):
        self.ligados, self.sumiu, self.quietos = {}, {}, set()
        self.inicio = self.ultimo = None

    def le(self, estado_, agora):
        """Devolve [("ligou" | "desligou", chave, leitura)]."""
        if self.ultimo is None or not 0 <= agora - self.ultimo <= 30:
            self.inicio = agora
        self.ultimo = agora
        silencio = agora - self.inicio < self.COMECO
        eventos = []
        for chave, v in estado_.items():
            if chave not in self.ligados:
                trocou = any(k not in estado_ and l["nome"] == v["nome"] for k, l in self.ligados.items())
                if not silencio and chave not in self.quietos and not trocou:   # trocou = só mudou de leitor
                    eventos.append(("ligou", chave, v))
                self.quietos.discard(chave)
            self.ligados[chave] = v
            self.sumiu.pop(chave, None)
        nomes = {v["nome"] for v in estado_.values()}
        for chave in [k for k in self.ligados if k not in estado_]:
            if agora - self.sumiu.setdefault(chave, agora) < self.SUMIU:
                continue
            v = self.ligados.pop(chave)
            del self.sumiu[chave]
            if v.get("dormindo"):
                self.quietos.add(chave)          # só dormiu: quando acordar também não avisa
            elif not silencio and v["nome"] not in nomes:       # mesmo nome = só trocou de leitor
                eventos.append(("desligou", chave, v))
        return eventos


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
