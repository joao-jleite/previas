"""Transcreve áudio de cliente do WhatsApp no próprio PC (Whisper local, nada sai da máquina).

Uso (sempre com o python do venv do Whisper):
    C:/Users/joao-/tools/whisper-venv/Scripts/python.exe transcrever.py audios/arquivo.ogg

Saída: o texto e, na última linha, CONFIANCA: alta | baixa.
"baixa" = trecho com fala incerta, ruído ou silêncio: não responder com base no
palpite; pedir que escreva (regra em prospeccao-freelas/whatsapp/vendas.md).
"""
import sys

import av
import numpy as np
from faster_whisper import WhisperModel

# Limiares de dúvida: avg_logprob abaixo disso = o modelo chutou palavras;
# no_speech_prob acima = provavelmente não é fala (ruído, música, silêncio).
LOGPROB_MIN = -0.8
NO_SPEECH_MAX = 0.6


def decodificar(caminho: str) -> np.ndarray:
    """Lê o .ogg/.opus e devolve mono float32 a 16 kHz.

    Feito à mão porque o av instalado no venv não aceita o argumento
    metadata_errors que o decode_audio do faster-whisper passa.
    """
    reamostrador = av.AudioResampler(format="s16", layout="mono", rate=16000)
    partes = []
    with av.open(caminho) as cont:
        for quadro in cont.decode(audio=0):
            for q in reamostrador.resample(quadro):
                partes.append(q.to_ndarray().reshape(-1))
        for q in reamostrador.resample(None):  # esvazia o buffer final
            partes.append(q.to_ndarray().reshape(-1))
    if not partes:
        raise ValueError("arquivo sem áudio")
    return np.concatenate(partes).astype(np.float32) / 32768.0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # console do Windows embaralha acento
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    try:
        audio = decodificar(sys.argv[1])
        modelo = WhisperModel("small", device="cpu", compute_type="int8")
        segs, info = modelo.transcribe(audio, language="pt", vad_filter=True)
        segs = list(segs)
    except Exception as e:  # arquivo corrompido, formato estranho, modelo ausente
        print(f"ERRO: {e}")
        print("CONFIANCA: baixa")
        return 1

    texto = " ".join(s.text.strip() for s in segs).strip()
    duvidosos = [s for s in segs if s.avg_logprob < LOGPROB_MIN or s.no_speech_prob > NO_SPEECH_MAX]
    print(f"duração: {info.duration:.0f} s")
    print(texto or "(nada reconhecido)")
    for s in duvidosos:
        print(f"  trecho incerto ({s.start:.0f}-{s.end:.0f} s): {s.text.strip()}")
    alta = bool(texto) and not duvidosos
    print(f"CONFIANCA: {'alta' if alta else 'baixa'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
