"""Testes rápidos (não tocam no seu programa nem nos seus dados). Rode: python testes.py

Usam uma pasta temporária no lugar do %APPDATA% e aparelhos de mentira, então não precisam de
nenhum periférico. Cobrem a gravação dos ajustes, a previsão de duração, os protocolos
(Razer, Logitech, HeadsetControl) e a leitura de atalhos.
"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest

DADOS = tempfile.mkdtemp(prefix="bateria_teste_")
os.environ["APPDATA"] = DADOS                      # antes de importar o programa
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import atalho  # noqa: E402
import bateria  # noqa: E402
import leitores  # noqa: E402
import nucleo  # noqa: E402
import painel  # noqa: E402


def lejson(caminho):
    with open(caminho, encoding="utf-8") as f:
        return json.load(f)


def escreve(caminho, texto):
    with open(caminho, "w", encoding="utf-8") as f:
        f.write(texto)


def zera():
    nucleo._cfg, nucleo._cfg_sujo, nucleo._hist, nucleo._hist_sujo = None, False, None, False
    nucleo.estado.clear()
    for n in os.listdir(nucleo.PASTA_DADOS) if os.path.isdir(nucleo.PASTA_DADOS) else []:
        os.remove(os.path.join(nucleo.PASTA_DADOS, n))


class TestaNucleo(unittest.TestCase):
    def setUp(self):
        zera()

    def test_gravacoes_ao_mesmo_tempo_nao_perdem_nada(self):
        def trabalha(n):
            for i in range(60):
                nucleo.muda_config(contador=n * 1000 + i)
                nucleo.atualiza(f"x{n}", "Teste", "mouse", 50 + (i % 5))
                nucleo.salva()
        fios = [threading.Thread(target=trabalha, args=(n,)) for n in range(4)]
        [f.start() for f in fios]
        [f.join() for f in fios]
        nucleo.salva()
        em_disco = lejson(nucleo.CONFIG)
        self.assertEqual(em_disco["contador"], nucleo.config()["contador"])
        self.assertEqual(set(lejson(nucleo.HISTORICO)), {f"x{n}" for n in range(4)})

    def test_config_devolve_copia_independente(self):
        c = nucleo.config()
        c["margens"]["principal"] = 99
        c["ocultos"].append("x")
        self.assertEqual(nucleo.PADRAO["margens"], {})
        self.assertEqual(nucleo.PADRAO["ocultos"], [])
        self.assertEqual(nucleo.config()["margens"], {})

    def test_json_corrompido_vira_copia_e_volta_ao_padrao(self):
        os.makedirs(nucleo.PASTA_DADOS, exist_ok=True)
        escreve(nucleo.CONFIG, "{ isto não é json")
        self.assertEqual(nucleo.config()["alerta"], nucleo.PADRAO["alerta"])
        self.assertTrue(os.path.exists(nucleo.CONFIG + ".corrompido"))

    def test_json_de_tipo_errado_nao_quebra(self):
        os.makedirs(nucleo.PASTA_DADOS, exist_ok=True)
        escreve(nucleo.CONFIG, "[1, 2, 3]")
        self.assertEqual(nucleo.config()["monitores"], "todos")

    def test_esquece_tira_do_historico_e_da_lista(self):
        nucleo.atualiza("a", "Aparelho A", "mouse", 40)
        nucleo.muda_config(ordem=["a"], ocultos=["a"])
        nucleo.esquece("a")
        cfg = nucleo.config()
        self.assertNotIn("a", cfg["conhecidos"])
        self.assertEqual((cfg["ordem"], cfg["ocultos"]), ([], []))
        self.assertNotIn("a", nucleo._hist)

    def test_ritmo_e_previsao(self):
        agora = int(time.time())
        pontos = [[agora - (10 - i) * 1800, 90 - i * 3, 0] for i in range(11)]        # 6 %/h durante 5 h
        r, horas = nucleo.ritmo(pontos, False)
        self.assertAlmostEqual(r, 6, delta=0.5)
        nucleo._hist = {"t": pontos}
        nucleo.estado["t"] = dict(nome="t", tipo="mouse", nivel=60, carregando=False, visto=agora, origem="")
        self.assertIn("Restam", nucleo.previsao("t"))

    def test_ritmo_ignora_lacuna_e_pouco_dado(self):
        agora = int(time.time())
        self.assertEqual(nucleo.ritmo([[agora - 600, 50, 0], [agora, 49, 0]], False)[0], None)
        lacuna = [[agora - 90000, 90, 0], [agora - 89000, 88, 0], [agora - 100, 50, 0], [agora, 49, 0]]
        self.assertEqual(nucleo.ritmo(lacuna, False)[0], None)         # PC desligado no meio: não conta


class RazerDeMentira:
    """Aparelho Razer simulado: responde 'ocupado' nas primeiras vezes e depois a bateria."""
    def __init__(self, ocupado=2, status_final=0x02, nivel=128):
        self.ocupado, self.status_final, self.nivel, self.ultimo, self.envios = ocupado, status_final, nivel, None, 0

    def send_feature_report(self, dados):
        self.ultimo, self.envios = bytearray(dados[1:]), self.envios + 1

    def get_feature_report(self, _id, tamanho):
        r = bytearray(self.ultimo)
        r[0] = 0x01 if self.envios <= self.ocupado else self.status_final
        r[9] = self.nivel
        r[88] = leitores._crc_razer(r)
        return bytes([0]) + bytes(r)


class TestaLeitores(unittest.TestCase):
    def test_razer_repete_quando_ocupado(self):
        h = RazerDeMentira(ocupado=2)
        r = leitores._razer(h, 0x1F, 0.1, 0x07, 0x80)
        self.assertIsNotNone(r)
        self.assertEqual((h.envios, round(r[9] * 100 / 255)), (3, 50))

    def test_razer_para_quando_nao_suportado(self):
        h = RazerDeMentira(ocupado=0, status_final=0x05)
        self.assertIsNone(leitores._razer(h, 0x1F, 0.1, 0x07, 0x80))
        self.assertEqual(h.envios, 1)

    def test_razer_rejeita_crc_errado(self):
        h = RazerDeMentira(ocupado=0)
        original = h.get_feature_report
        h.get_feature_report = lambda i, t: original(i, t)[:-2] + b"\x00\x00"
        self.assertIsNone(leitores._razer(h, 0x1F, 0.1, 0x07, 0x80))

    def test_tabela_razer(self):
        self.assertEqual(len(leitores.RAZER), 72)
        self.assertEqual(leitores.RAZER[0x00E2], (0x1F, 3, 59.9))      # Basilisk V4 Pro: interface 3
        self.assertEqual(leitores.RAZER[0x0062][2], 400)               # Atheris: resposta lenta
        self.assertNotIn(0x9F, {t for t, _, _ in leitores.RAZER.values()})

    def test_logitech_status_de_carga(self):
        self.assertEqual(leitores._carga(0), (False, False))
        self.assertEqual(leitores._carga(1), (True, False))
        self.assertEqual(leitores._carga(3), (False, True))           # carga completa
        self.assertEqual(leitores._carga(4), (True, False))           # carga lenta

    def test_headsetcontrol(self):
        texto = json.dumps({"devices": [
            {"device": "A", "id_vendor": "0x1038", "id_product": "1",
             "battery": {"status": "BATTERY_CHARGING", "level": -1}},
            {"device": "B", "id_vendor": "0x1", "id_product": "2",
             "battery": {"status": "BATTERY_AVAILABLE", "level": -1}},
            {"device": "C é ç", "id_vendor": "0x2", "id_product": "3",
             "battery": {"status": "BATTERY_AVAILABLE", "level": 55}}]})
        lista = leitores.interpreta_headsetcontrol(texto)
        self.assertEqual([(n, nivel, c) for _, n, nivel, c, _ in lista], [("A", None, True), ("C é ç", 55, False)])


class TestaVersao122(unittest.TestCase):
    def setUp(self):
        zera()

    def test_sem_previsao_de_carga_quando_ja_esta_cheio(self):
        agora = time.time()
        nucleo._hist = {"m": [[int(agora - 3600 + i * 600), 40 + i * 10, 1] for i in range(7)]}
        nucleo.estado["m"] = dict(nome="M", tipo="mouse", nivel=100, carregando=True, visto=agora, origem="")
        self.assertIsNone(nucleo.previsao("m"))

    def test_duracao_arredonda_para_1_h(self):
        self.assertEqual(nucleo._duracao(0.99), "1 h")
        self.assertEqual(nucleo._duracao(0.5), "30 min")

    def test_leitura_velha_sai_da_barra(self):
        nucleo.atualiza("a", "A", "mouse", 50)
        nucleo.atualiza("b", "B", "mouse", 60)
        nucleo.estado["a"]["visto"] -= 600
        nucleo.expira(300)
        self.assertEqual(set(nucleo.instantaneo()), {"b"})

    def test_esquece_apaga_historico_mesmo_sem_ter_lido_antes(self):
        nucleo.atualiza("a", "A", "mouse", 50)
        nucleo.salva()
        nucleo._hist = None                     # como logo depois de abrir o programa
        nucleo.esquece("a")
        self.assertNotIn("a", lejson(nucleo.HISTORICO))

    def test_logitech_unificada_codigo_4_e_erro_nao_carga(self):
        self.assertEqual(leitores._carga(4, unificada=True), (False, False))
        self.assertEqual(leitores._carga(2, unificada=True), (True, False))
        self.assertEqual(leitores._carga(4), (True, False))


class TestaVersao130(unittest.TestCase):
    def setUp(self):
        zera()

    def carga(self, niveis):
        d, saida = nucleo.DetectaCarga(), []
        for i, n in enumerate(niveis):
            saida.append(d.le(n, 1000 + i * 60))
        return saida

    def test_oscilacao_do_headset_nao_vira_carga(self):
        reais = [33, 30, 30, 30, 35, 30, 28, 35, 30, 28, 30, 35, 30, 28, 35, 30, 28, 33, 28, 33, 28, 33] * 4
        self.assertNotIn(True, self.carga(reais))

    def test_subida_firme_vira_carga_e_queda_desliga(self):
        s = self.carga([25] * 8 + list(range(26, 70, 2)) + list(range(66, 50, -2)))
        self.assertTrue(s[25])
        self.assertFalse(s[-1])

    def test_cheio_continua_carregando_e_parado_no_meio_desliga(self):
        self.assertTrue(self.carga([60] * 6 + list(range(62, 101, 2)) + [100] * 40)[-1])
        self.assertFalse(self.carga([20] * 6 + list(range(22, 51, 2)) + [50] * 40)[-1])

    def test_dormindo_fica_um_tempo_e_depois_sai(self):
        nucleo.atualiza("m", "M", "mouse", 50)
        nucleo.dorme("m")
        nucleo.estado["m"]["visto"] -= 600
        nucleo.expira(300)
        self.assertIn("m", nucleo.instantaneo())
        nucleo.estado["m"]["dormiu"] -= nucleo.SONECA + 1
        nucleo.expira(300)
        self.assertNotIn("m", nucleo.instantaneo())

    def pontos(self, dias, horas=4):
        base = time.mktime((2026, 3, 1, 10, 0, 0, 0, 0, -1))
        return [[int(base + d * 86400 + i * 600), 90 - d * 10 - i // 3, 0]
                for d in range(dias) for i in range(horas * 6 + 1)]

    def test_horas_por_dia(self):
        agora = time.mktime((2026, 3, 20, 12, 0, 0, 0, 0, -1))
        self.assertAlmostEqual(nucleo.horas_por_dia(self.pontos(3), agora), 4, delta=0.1)
        self.assertIsNone(nucleo.horas_por_dia(self.pontos(2), agora))

    def test_horario_do_aviso_atravessa_a_meia_noite(self):
        def em(dia, h):
            return time.mktime((2026, 3, dia, h, 30, 0, 0, 0, -1))
        self.assertIsNone(nucleo.dia_da_noite(22, em(5, 21)))
        self.assertEqual(nucleo.dia_da_noite(22, em(5, 22)), "2026-03-05")
        self.assertEqual(nucleo.dia_da_noite(22, em(6, 1)), "2026-03-05")
        self.assertIsNone(nucleo.dia_da_noite(22, em(6, 3)))

    def test_nao_aguenta_amanha(self):
        nucleo._hist = {"m": self.pontos(4)}
        base = dict(nome="M", tipo="mouse", carregando=False, visto=time.time(), origem="")
        nucleo.estado["m"] = dict(base, nivel=5)
        self.assertIn("5%", nucleo.nao_aguenta_amanha("m", 15))
        nucleo.estado["m"] = dict(base, nivel=90)
        self.assertIsNone(nucleo.nao_aguenta_amanha("m", 15))
        nucleo.estado["m"] = dict(base, nivel=5, carregando=True)
        self.assertIsNone(nucleo.nao_aguenta_amanha("m", 15))

    def test_ultima_recarga(self):
        self.assertIsNone(nucleo.ultima_recarga([[1, 33, 0], [2, 40, 0]]))
        self.assertEqual(nucleo.ultima_recarga([[1, 15, 0], [2, 27, 1], [3, 39, 1], [4, 38, 0]]), (3, 39))
        self.assertEqual(nucleo.ultima_recarga([[1, 20, 0], [2, 80, 0]]), (2, 80))

    def test_painel_desenha_com_e_sem_historico(self):
        v = dict(nome="M", tipo="mouse", nivel=50, carregando=False)
        agora = int(time.time())
        for h in ([], [[agora - 600, 51, 0], [agora, 50, 0]]):
            img = painel.desenha(v, h, None, 1.5, False, bateria.fonte_texto)
            self.assertEqual(img.size[0], 510)


class TestaVersao140(unittest.TestCase):
    def setUp(self):
        zera()

    def test_corsair_void_interpreta_a_resposta(self):
        self.assertEqual(leitores.interpreta_void([100, 0, 48, 177, 1]), (48, 1))         # resposta real
        self.assertEqual(leitores.interpreta_void([100, 0, 0x80 | 48, 177, 5]), (48, 5))  # microfone erguido
        self.assertEqual(leitores.interpreta_void([100, 0, 0, 51, 0]), (None, 0))         # headset desligado
        self.assertIsNone(leitores.interpreta_void([0x66, 1, 2, 3, 4]))
        self.assertIsNone(leitores.interpreta_void([]))

    def test_corsair_void_na_tomada_desconta_o_excesso(self):
        f = nucleo.FiltroVoid()
        self.assertEqual(f.le(24, 1, 0), (24, False, False))
        self.assertEqual(f.le(82, 5, 30), (28, True, True))
        self.assertEqual(f.le(70, 5, 60), (28, True, True))          # não anda para trás carregando
        self.assertEqual(f.le(100, 4, 90), (100, True, False))
        self.assertEqual(f.le(100, 1, 91), (100, False, True))       # acabou de sair: leitura ainda não vale
        self.assertEqual(f.le(94, 1, 120), (94, False, False))

    def test_corsair_void_oscilacao_some_na_mediana(self):
        f = nucleo.FiltroVoid()
        self.assertEqual([f.le(n, 1, i * 30)[0] for i, n in enumerate([30, 30, 30, 35, 30, 28, 30])][2:], [30] * 5)

    def test_conserta_historico_inflado(self):
        antes = [[0, 24, 0], [240, 82, 0], [600, 86, 0], [1080, 37, 0], [1500, 36, 0]]
        self.assertEqual(nucleo.conserta_void(antes),
                         [[0, 24, 0], [240, 28, 1], [600, 32, 1], [1080, 37, 0], [1500, 36, 0]])

    def test_migra_leva_historico_e_ordem(self):
        nucleo.atualiza("m", "Mouse", "mouse", 50)
        nucleo.atualiza("cue1", "Headset", "headset", 40)
        nucleo.muda_config(ordem=["cue1", "m"], ocultos=["cue1"])
        nucleo.migra("cue1", "void0a55")
        cfg = nucleo.config()
        self.assertEqual((cfg["ordem"], cfg["ocultos"]), (["void0a55", "m"], ["void0a55"]))
        self.assertNotIn("cue1", cfg["conhecidos"])
        self.assertEqual(lejson(nucleo.HISTORICO)["void0a55"][0][1], 40)
        self.assertNotIn("cue1", nucleo.instantaneo())

    def test_bluetooth_ignora_a_primeira_leitura(self):
        leituras = iter([[("X", "Xbox Controller", 50)], [("X", "Xbox Controller", 78)]])
        original, espera = leitores.bluetooth_com_bateria, leitores.espera
        vistos = []

        def para(_):
            vistos.append({k: v["nivel"] for k, v in nucleo.instantaneo().items()})
            return len(vistos) == 2
        leitores.bluetooth_com_bateria, leitores.espera = lambda: next(leituras), para
        try:
            leitores.le_bluetooth()
        finally:
            leitores.bluetooth_com_bateria, leitores.espera = original, espera
        self.assertEqual(vistos, [{}, {"btX": 78}])

    def test_carga_com_nivel_parado(self):
        agora = int(time.time())
        nucleo._hist = {"x": [[agora - 1800, 11, 0], [agora - 1200, 10, 1], [agora - 600, 10, 1]]}
        nucleo.estado["x"] = dict(nome="X", tipo="mouse", nivel=10, carregando=True, visto=agora, origem="")
        self.assertTrue(nucleo.carga_sem_nivel("x"))
        self.assertIsNone(nucleo.previsao("x"))
        nucleo.estado["x"]["nivel"] = 12
        self.assertFalse(nucleo.carga_sem_nivel("x"))

    def test_recarga_usa_a_porcentagem_de_depois_da_tomada(self):
        self.assertEqual(nucleo.ultima_recarga([[1, 10, 0], [2, 10, 1], [3, 10, 1], [4, 75, 0], [5, 74, 0]]), (4, 75))

    def test_ritmo_ignora_queda_impossivel(self):
        base = [[i * 600, 95 - i, 0] for i in range(12)]
        falso = base + [[12 * 600 + i * 600, 40 - i, 0] for i in range(12)]
        self.assertAlmostEqual(nucleo.ritmo(falso, False)[0], 6, delta=0.2)

    def test_config_com_valor_estragado_usa_o_padrao(self):
        os.makedirs(nucleo.PASTA_DADOS, exist_ok=True)
        escreve(nucleo.CONFIG, json.dumps({"alerta": "abc", "ordem": None, "tamanho": 1, "aviso_cheio": False}))
        cfg = nucleo.config()
        self.assertEqual((cfg["alerta"], cfg["ordem"], cfg["tamanho"], cfg["aviso_cheio"]), (15, [], 1, False))

    def test_logitech_headset_por_tensao(self):
        original = leitores._hidpp
        try:
            leitores._hidpp = lambda *a, **k: bytes([3859 >> 8, 3859 & 0xFF, 0x03])
            self.assertEqual(leitores._bateria_logi(None, None, 1, {0x1F20: 5}), (60, True))
            leitores._hidpp = lambda *a, **k: bytes([0, 0, 0])                    # headset desligado
            self.assertIsNone(leitores._bateria_logi(None, None, 1, {0x1F20: 5}))
        finally:
            leitores._hidpp = original

    def test_faixa_nos_tres_estilos(self):
        itens = [dict(chave="a", tipo="mouse", nivel=n, carregando=c, dormindo=z)
                 for n, c, z in ((0, False, False), (100, True, False), (50, False, True))]
        larguras = {e: bateria.desenha_faixa(itens, 48, 1.25, 15, e)[0].width for e in ("numero", "pilha", "compacto")}
        self.assertGreater(larguras["pilha"], larguras["numero"])
        self.assertGreater(larguras["pilha"], larguras["compacto"])


class TestaAtalho(unittest.TestCase):
    def test_cria_e_le(self):
        destino = os.path.join(DADOS, "teste.lnk")
        atalho.cria(destino, sys.executable, '"C:\\pasta com espaço\\x.py" --inicio', DADOS, "", "teste", atalho.AUMID)
        self.assertEqual(atalho.le(destino), (sys.executable, '"C:\\pasta com espaço\\x.py" --inicio'))
        self.assertIsNone(atalho.le(os.path.join(DADOS, "nao-existe.lnk")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
