"""Olhada rápida do WhatsApp comercial para as tarefas raiku-freela (Haiku) e sonnet-freela (Sonnet).

Pedido do João em 18/11/2026: em horário comercial, um agente barato olha a cada 20 min e só chama o modelo
maior quando há gente para responder. Este script faz a parte mecânica, para o Haiku quase não precisar pensar.

Uso (na pasta prospeccao-previas, com PYTHONUTF8=1):
  python freela.py js                 imprime o JS que lê a lista de conversas (colar no javascript_tool)
  python freela.py checar < saida.txt cruza a saída do JS com a fila; imprime NADA ou PASSAR e grava freela_passagem.json
  python freela.py pagina N           imprime o JS que devolve a página N da última leitura (quando o JS disse MAIS)
  python freela.py ignorar CHAVE motivo   não passar de novo esta mensagem (robô, saudação, item só do João já avisado)
  python freela.py apelido "TITULO" NUMERO  a conversa aparece na lista com TITULO (nome do perfil), mas é o NUMERO da fila
  python freela.py fable              conta uma chamada ao Fable hoje; recusa acima do teto do dia
  python freela.py status             passagem atual, ignorados de hoje e Fable de hoje

CHAVE = "titulo|hora" da conversa na lista (como sai no checar). Nova mensagem muda a hora e a chave.
"""
import json
import re
import subprocess
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

PASTA = Path(__file__).resolve().parent
FILA = PASTA / 'whatsapp_fila.json'
ESTADO = PASTA / 'freela_estado.json'
PASSAGEM = PASTA / 'freela_passagem.json'
APELIDOS = PASTA / 'freela_apelidos.json'  # titulo normalizado -> numero; não zera na virada do dia
TELEGRAM = PASTA / 'telegram.py'

FABLE_TETO = 3  # chamadas ao Fable por dia (proposta, negociação, jogada ousada)
DESCONHECIDOS_POR_RODADA = 3  # avisos ao João por olhada, para não inundar o Telegram

# Conversas que nunca passam (Dermatech, o próprio número, contatos pessoais citados nas regras).
PULAR_DIGITOS = ['11998891401', '11947202574', '31971314807', '3171314807', '11992279903']
PULAR_NOMES = ['dermatech', 'mkt dermatech', 'meu numero', 'gui dias', 'voce']

# Ícones de "enviada/entregue/lida": se a prévia da conversa tem um deles, a última mensagem é nossa.
JS = r"""
for (let i=0;i<60 && !document.querySelector('#pane-side [role="row"]');i++) await new Promise(r=>setTimeout(r,1000));
const dlg=((document.querySelector('[role="dialog"]')||{}).innerText||'').replace(/\s+/g,' ').slice(0,90);
const IGN=__IGN__;
const rows=[...document.querySelectorAll('#pane-side [role="row"]')];
const lim=s=>s.replace(/[=;&?|]/g,' ').replace(/\s+/g,' ').trim();
const out=[];
for (const x of rows) {
  if (/wds-ic-(read|delivered|sent|pending|clock|time|check|dblcheck)/.test(x.innerHTML)) continue;
  // 16/12/2026: o WhatsApp Web passou a pôr "N mensagens não lidas" antes do título; sem tirar essa linha,
  // a conversa não lida (justamente quem espera resposta) caía no teste da hora e sumia da olhada.
  let t=x.innerText.split('\n').map(s=>s.trim()).filter(s=>s && !/^\d+ mensage(m|ns) não lidas?$/i.test(s));
  if (t.length && t[0].length===1) t=t.slice(1);
  const hora=t[1]||'';
  if (!/^\d\d:\d\d$/.test(hora) && hora!=='Ontem') continue;
  const tit=lim(t[0]).slice(0,30);  // mesma forma da chave gravada pelo checar/ignorar
  if (IGN.includes(tit+'|'+hora)) continue;
  out.push(tit+' ¦ '+hora+' ¦ '+lim(t.slice(2).join(' ')).slice(0,45));
}
window.__fl=out;
(dlg?'AVISO '+lim(dlg)+'\n':'')+'LINHAS '+out.length+'\n'+out.slice(0,12).join('\n')+(out.length>12?'\nMAIS':'')
"""

JS_PAGINA = "window.__fl.slice(__I__*12,__I__*12+12).join('\\n')+(window.__fl.length>__I__*12+12?'\\nMAIS':'')"


def norm(s: str) -> str:
    """minúsculas, sem acento, só letras e números (para casar nome da lista com nome da fila)."""
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', ' ', s).strip()


def digitos(s: str) -> str:
    return re.sub(r'\D', '', s)


def ler_json(p: Path, padrao):
    try:
        return json.loads(p.read_text(encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError):
        return padrao


def gravar_json(p: Path, dado) -> None:
    # binário + \n: evita o CRLF do Windows (memória write_text vira CRLF)
    p.write_bytes(json.dumps(dado, ensure_ascii=False, indent=1).encode('utf-8'))


def estado() -> dict:
    e = ler_json(ESTADO, {})
    hoje = datetime.now().strftime('%Y-%m-%d')
    if e.get('dia') != hoje:
        # dia novo: zera contadores; o que foi ignorado ontem às HH:MM aparece hoje como "Ontem" na lista
        ontem = {f"{k.split('|')[0]}|Ontem": v for k, v in e.get('ignorados', {}).items() if not k.endswith('|Ontem')}
        e = {'dia': hoje, 'ignorados': ontem, 'fable': 0, 'avisados': []}
    return e


def contatos_fila() -> list:
    d = ler_json(FILA, [])
    itens = d if isinstance(d, list) else next((v for v in d.values() if isinstance(v, list)), [])
    vistos, saida = set(), []
    for c in itens:
        num = digitos(str(c.get('numero', '')))
        if num and num not in vistos:
            vistos.add(num)
            saida.append({'nome': c.get('nome', ''), 'numero': num, 'tipo': c.get('tipo', ''),
                          'etapa': c.get('etapa', ''), 'status': c.get('status', ''), 'obs': c.get('obs') or ''})
    return saida


def casar(titulo: str, previa: str, fila: list):
    """Acha o contato da fila pela conversa da lista: número (8 últimos dígitos), nome, ou nome da empresa na prévia.

    Comparação também sem espaços ("Ultracor Tintas" x "Ultra Cor"); a prévia cobre robô que se apresenta
    com o nome da empresa enquanto a conversa mostra o nome da pessoa ("claudemir sobral" x PH Nova Clean).
    """
    dig = digitos(titulo)
    if len(dig) >= 10:
        return next((c for c in fila if c['numero'][-8:] == dig[-8:]), None)
    n = norm(titulo.lstrip('~'))
    if len(n) < 4:
        return None
    nj = n.replace(' ', '')
    # Perfil comercial mostra o nome que a pessoa escolheu, não o da fila ("Mizuno | Consultor Imobiliário" x
    # "Corretor Takahiki Mizuma", 19/11/2026: áudio de 3 min ficou 1h47 parado). Vale o apelido gravado e,
    # na falta dele, o título citado na obs do envio ("conta comercial mostra ...").
    num = ler_json(APELIDOS, {}).get(nj)
    if num:
        achado = next((c for c in fila if c['numero'][-8:] == num[-8:]), None)
        if achado:
            return achado
    for c in fila:
        # só o trecho depois de "mostra", e casando pelo começo: palavra solta ("Consultor") não basta
        m = re.search(r'mostra\s+(.+)', c.get('obs', ''), re.I)
        seg = norm(m.group(1)).replace(' ', '') if m else ''
        if len(seg) >= 6 and len(nj) >= 6 and (seg.startswith(nj) or nj.startswith(seg)):
            return c
    for c in fila:
        cn = norm(c['nome'])
        cj = cn.replace(' ', '')
        if cn and (cn == n or (len(cj) >= 5 and (cj in nj or nj in cj))):
            return c
    pj = norm(previa).replace(' ', '')
    for c in fila:
        cj = norm(c['nome']).replace(' ', '')
        if len(cj) >= 7 and cj in pj:
            return c
    return None


def pular(titulo: str) -> bool:
    dig = digitos(titulo)
    if dig and any(dig.endswith(p[-8:]) for p in PULAR_DIGITOS):
        return True
    n = f' {norm(titulo)} '
    return any(f' {p} ' in n for p in PULAR_NOMES)  # palavra inteira: "Jonatha Dermatech", "(você)"


def telegram(texto: str) -> None:
    try:
        subprocess.run([sys.executable, str(TELEGRAM), 'envia', texto], timeout=60, check=False)
    except Exception as e:  # aviso não pode derrubar a olhada
        print(f'(telegram falhou: {e})')


def cmd_js() -> None:
    e = estado()
    print(JS.replace('__IGN__', json.dumps(list(e['ignorados'].keys()), ensure_ascii=False)).strip())


def cmd_checar() -> None:
    texto = sys.stdin.read()
    e = estado()
    if 'AVISO' in texto and re.search(r'outra janela|QR|restri|an[aá]lise|bloque', texto, re.I):
        print('PARAR: o WhatsApp Web mostrou aviso (outra janela, QR ou restrição). Não abra nada; termine.')
        if re.search(r'QR|restri|an[aá]lise|bloque', texto, re.I):
            telegram('raiku-freela: o WhatsApp Web mostrou aviso de QR/restrição. Confira o número comercial.')
        return
    fila = contatos_fila()
    passar, novos = [], []
    for linha in texto.splitlines():
        partes = [p.strip() for p in linha.split('¦')]
        if len(partes) < 3:
            continue
        titulo, hora, previa = partes[0], partes[1], partes[2]
        chave = f'{titulo}|{hora}'
        if chave in e['ignorados'] or pular(titulo):
            continue
        c = casar(titulo, previa, fila)
        if c:
            passar.append({**c, 'titulo': titulo, 'hora': hora, 'previa': previa, 'chave': chave})
        elif chave not in e['avisados']:
            novos.append((titulo, hora, previa))
    for titulo, hora, previa in novos[:DESCONHECIDOS_POR_RODADA]:
        telegram(f'WhatsApp comercial: conversa que não casei com a fila, {titulo} às {hora}: "{previa}". '
                 'Ninguém respondeu. Se for da prospecção: python freela.py apelido "TITULO" NUMERO.')
        e['avisados'].append(chave)
    gravar_json(ESTADO, e)
    if not passar:
        print('NADA' + (f' (avisei o João de {len(novos[:DESCONHECIDOS_POR_RODADA])} conversa(s) fora da fila)' if novos else ''))
        return
    gravar_json(PASSAGEM, {'criado': datetime.now().strftime('%Y-%m-%d %H:%M'), 'itens': passar})
    print(f'PASSAR {len(passar)}')
    for p in passar:
        print(f"- {p['nome']} ({p['numero']}, {p['tipo']}, etapa {p['etapa'] or '-'}) {p['hora']}: {p['previa']}  [chave {p['chave']}]")


def cmd_pagina(i: str) -> None:
    print(JS_PAGINA.replace('__I__', str(int(i))))


def cmd_ignorar(chave: str, motivo: str) -> None:
    e = estado()
    e['ignorados'][chave] = {'motivo': motivo, 'quando': datetime.now().strftime('%H:%M')}
    gravar_json(ESTADO, e)
    print(f'ignorado: {chave}')


def cmd_apelido(titulo: str, numero: str) -> None:
    num = digitos(numero)
    if not any(c['numero'][-8:] == num[-8:] for c in contatos_fila()):
        print(f'ERRO: {numero} não está na whatsapp_fila.json')
        sys.exit(1)
    # mesma limpeza que o JS faz no título da lista, para a chave bater
    limpo = re.sub(r'\s+', ' ', re.sub(r'[=;&?|]', ' ', titulo)).strip()[:30]
    a = ler_json(APELIDOS, {})
    a[norm(limpo).replace(' ', '')] = num
    gravar_json(APELIDOS, a)
    print(f'apelido: "{limpo}" -> {num}')


def cmd_fable() -> None:
    e = estado()
    if e['fable'] >= FABLE_TETO:
        print(f'RECUSADO: já foram {e["fable"]} chamadas ao Fable hoje (teto {FABLE_TETO}). Resolva com o Sonnet.')
        sys.exit(1)
    e['fable'] += 1
    gravar_json(ESTADO, e)
    print(f'ok: Fable {e["fable"]}/{FABLE_TETO} hoje')


def cmd_status() -> None:
    e = estado()
    print(json.dumps({'estado': e, 'passagem': ler_json(PASSAGEM, None)}, ensure_ascii=False, indent=1))


def main() -> int:
    sys.stdout.reconfigure(encoding='utf-8')
    a = sys.argv[1:]
    try:
        if a[:1] == ['js']:
            cmd_js()
        elif a[:1] == ['checar']:
            cmd_checar()
        elif a[:1] == ['pagina'] and len(a) == 2:
            cmd_pagina(a[1])
        elif a[:1] == ['ignorar'] and len(a) >= 3:
            cmd_ignorar(a[1], ' '.join(a[2:]))
        elif a[:1] == ['apelido'] and len(a) == 3:
            cmd_apelido(a[1], a[2])
        elif a[:1] == ['fable']:
            cmd_fable()
        elif a[:1] == ['status']:
            cmd_status()
        else:
            print(__doc__)
            return 2
    except Exception as ex:
        print(f'ERRO: {ex}')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
