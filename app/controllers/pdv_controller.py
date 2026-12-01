# ============================================================
# controllers/pdv_controller.py — Ponto de Venda
# ============================================================
# O PDV funciona assim:
# 1. GET /pdv        → tela com produtos + campo de cliente
# 2. O carrinho vive inteiro no JavaScript (sessionStorage)
# 3. POST /pdv/finalizar → recebe um JSON com os itens
#                          cria Venda + ItensVenda + baixa estoque
# ============================================================

import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated
from fastapi import APIRouter, Depends, Request, Form, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, case
from sqlalchemy.orm import Session

from app.database import Session as SessionLocal, get_db
from app.models.venda import FechamentoDiario, Venda, ItemVenda
from app.models.produtos import Produto, EstoqueTamanho, EstoqueVariacao, Tamanho, ordenar_tamanhos
from app.models.categoria import Categoria
from app.models.produtos import CATEGORIAS_PDV
from app.models.filial import EstoqueFilial, FILIAIS
from app.models.usuario import Usuario
from app.controllers.estoque_controller import garantir_estoque_filiais
from app.pix import gerar_pix
from app.auth import get_usuario_logado

router = APIRouter(prefix="/pdv", tags=["PDV"])
templates = Jinja2Templates(directory="app/templates")
FORMAS_PAGAMENTO = {"credito", "debito", "dinheiro", "pix", "convite", "cortesia", "rfid"}

# O Brasil não adota horário de verão desde 2019. Usar UTC-3 evita depender do
# pacote tzdata, que não vem instalado em algumas instalações do Windows.
FUSO_HORARIO = timezone(timedelta(hours=-3), name="America/Sao_Paulo")


def data_hora_brasilia(valor: datetime | None) -> str:
    """Formata datas armazenadas em UTC para o horário local do recibo."""
    if valor is None:
        return "Não informada"
    if valor.tzinfo is None:
        valor = valor.replace(tzinfo=timezone.utc)
    return valor.astimezone(FUSO_HORARIO).strftime("%d/%m/%Y %H:%M:%S")


templates.env.filters["data_hora_brasilia"] = data_hora_brasilia


def fechar_dia(db: Session, data_referencia: date, automatico: bool = False) -> FechamentoDiario:
    """Cria ou atualiza o resumo de vendas de uma data, inclusive quando o total é zero."""
    # SQLite grava CURRENT_TIMESTAMP em UTC. Convertemos os limites do dia de
    # Brasília para UTC antes da consulta, para que uma venda feita às 22h não
    # seja contabilizada no dia seguinte.
    inicio = datetime.combine(data_referencia, time.min, tzinfo=FUSO_HORARIO)
    fim = inicio + timedelta(days=1)
    inicio_utc = inicio.astimezone(timezone.utc).replace(tzinfo=None)
    fim_utc = fim.astimezone(timezone.utc).replace(tzinfo=None)
    total, quantidade = (
        db.query(
            func.coalesce(func.sum(Venda.total_liquido), 0.0),
            func.count(Venda.id),
        )
        .filter(Venda.criado_em >= inicio_utc, Venda.criado_em < fim_utc)
        .one()
    )

    fechamento = db.query(FechamentoDiario).filter(FechamentoDiario.data == data_referencia).first()
    if not fechamento:
        fechamento = FechamentoDiario(data=data_referencia)
        db.add(fechamento)

    fechamento.total_vendido = round(float(total or 0.0), 2)
    fechamento.quantidade_vendas = int(quantidade or 0)
    fechamento.fechado_em = datetime.now(FUSO_HORARIO).replace(tzinfo=None)
    fechamento.fechado_automaticamente = fechamento.fechado_automaticamente or automatico
    db.commit()
    db.refresh(fechamento)
    return fechamento


def executar_fechamento_automatico() -> None:
    """Fecha o dia atual e recupera somente o dia anterior se o sistema reiniciou."""
    agora = datetime.now(FUSO_HORARIO)
    db = SessionLocal()
    try:
        if agora.hour == 23 and agora.minute == 59:
            fechar_dia(db, agora.date(), automatico=True)
        else:
            ontem = agora.date() - timedelta(days=1)
            if not db.query(FechamentoDiario.id).filter(FechamentoDiario.data == ontem).first():
                fechar_dia(db, ontem, automatico=True)
    finally:
        db.close()


def obter_tamanho_id_item(item: dict) -> int | None:
    """Lê o identificador do tamanho; o nome não é uma fonte confiável."""
    tamanho_id = item.get("tamanho_id")
    if tamanho_id in (None, ""):
        return None
    try:
        tamanho_id = int(tamanho_id)
    except (TypeError, ValueError):
        raise ValueError("tamanho inválido")
    if tamanho_id <= 0:
        raise ValueError("tamanho inválido")
    return tamanho_id


def obter_cor_item(item: dict) -> str | None:
    cor = item.get("cor")
    if cor in (None, ""):
        return None
    cor = str(cor).strip()
    if not cor or len(cor) > 50:
        raise ValueError("cor inválida")
    return cor


@router.get("/")
def tela_pdv(
    request: Request,
    db: Session = Depends(get_db),
    usuario = Depends(get_usuario_logado)
):
    """
    Carrega a tela do PDV com todos os produtos ativos
    e a lista de clientes para o campo de busca.
    """
    produtos  = (
        db.query(Produto)
        .join(Categoria, Produto.categoria_id == Categoria.id)
        .filter(Produto.ativo == True, func.lower(Categoria.nome).in_(CATEGORIAS_PDV))
        .order_by(Produto.nome)
        .all()
    )
    tamanhos = ordenar_tamanhos(db.query(Tamanho).filter(Tamanho.ativo == True).all())
    garantir_estoque_filiais(db)
    # Os itens de consumo não têm estoque: exibimos o total vendido no dia.
    hoje = datetime.now(FUSO_HORARIO).date()
    inicio_hoje = datetime.combine(hoje, time.min, tzinfo=FUSO_HORARIO).astimezone(timezone.utc).replace(tzinfo=None)
    inicio_amanha = inicio_hoje + timedelta(days=1)
    fechamento_de_hoje = db.query(FechamentoDiario).filter(FechamentoDiario.data == hoje).first()
    # Depois de fechar o dia manualmente, o próximo consumo começa uma nova
    # contagem, sem apagar o histórico já consolidado.
    inicio_contagem = fechamento_de_hoje.fechado_em if fechamento_de_hoje else inicio_hoje
    vendas_hoje = dict(
        db.query(ItemVenda.produto_id, func.coalesce(func.sum(ItemVenda.quantidade), 0))
        .join(Venda, ItemVenda.venda_id == Venda.id)
        .filter(Venda.criado_em >= inicio_contagem, Venda.criado_em < inicio_amanha)
        .group_by(ItemVenda.produto_id)
        .all()
    )

    return templates.TemplateResponse(
        request,
        "pdv/index.html",
        {
            "request":             request,
            "usuario":             usuario,
            "produtos":            produtos,
            "tamanhos":            tamanhos,
            "filiais": FILIAIS,
            "estoque_filiais": {
                (saldo.produto_id, saldo.filial): saldo.quantidade
                for saldo in (
                    db.query(EstoqueFilial)
                    .join(Produto, EstoqueFilial.produto_id == Produto.id)
                    .join(Categoria, Produto.categoria_id == Categoria.id)
                    .filter(Produto.ativo == True, func.lower(Categoria.nome) == "cookies")
                    .all()
                )
            },
            "vendas_hoje": vendas_hoje,
            "funcionarios": db.query(Usuario).filter(Usuario.role == "funcionario", Usuario.ativo == True).order_by(Usuario.nome).all(),
            "canamaniacos": db.query(Usuario).filter(Usuario.role == "cliente", Usuario.ativo == True).order_by(Usuario.nome).all(),
        }
    )


@router.post("/pix")
def gerar_pix_carrinho(
    carrinho_json: str = Form(..., max_length=100000),
    filial: str = Form(...),
    valor_pix: str = Form(""),
    funcionario_comprador_id: str = Form(""),
    desconto_manual_percentual: str = Form("0"),
    canamaniaco_id: str = Form(""),
    pontos_resgatar: str = Form("0"),
    db: Session = Depends(get_db),
    usuario=Depends(get_usuario_logado),
):
    """Gera um QR Code Pix para o total da venda ou para a parcela Pix."""
    if filial not in FILIAIS:
        raise HTTPException(status_code=400, detail="Loja inválida.")
    try:
        itens = json.loads(carrinho_json)
        if not isinstance(itens, list) or not 1 <= len(itens) <= 500:
            raise ValueError()
        quantidades = {}
        for item in itens:
            if not isinstance(item, dict):
                raise ValueError()
            produto_id, quantidade = item.get("produto_id"), item.get("quantidade")
            if type(produto_id) is not int or type(quantidade) is not int or produto_id <= 0 or not 1 <= quantidade <= 100000:
                raise ValueError()
            quantidades[produto_id] = quantidades.get(produto_id, 0) + quantidade
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Carrinho inválido. Confira os itens e quantidades.") from None

    total = Decimal("0")
    for produto_id, quantidade in quantidades.items():
        produto = (
            db.query(Produto).join(Categoria, Produto.categoria_id == Categoria.id)
            .filter(Produto.id == produto_id, Produto.ativo == True, func.lower(Categoria.nome).in_(CATEGORIAS_PDV))
            .first()
        )
        if not produto:
            raise HTTPException(status_code=400, detail="Um produto não está mais disponível.")
        if not produto.eh_consumo:
            saldo = db.query(EstoqueFilial).filter(
                EstoqueFilial.produto_id == produto_id, EstoqueFilial.filial == filial,
            ).first()
            if not saldo or saldo.quantidade < quantidade:
                raise HTTPException(status_code=400, detail="Estoque insuficiente na loja selecionada.")
        try:
            preco = Decimal(str(produto.preco))
        except InvalidOperation:
            raise HTTPException(status_code=400, detail="Produto sem preço válido.") from None
        if not preco.is_finite() or preco < 0:
            raise HTTPException(status_code=400, detail="Produto com preço inválido.")
        total += preco * quantidade

    funcionario_comprador = None
    funcionario_comprador_id = funcionario_comprador_id if isinstance(funcionario_comprador_id, str) else ""
    if funcionario_comprador_id.strip():
        try:
            funcionario_id = int(funcionario_comprador_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Funcionário inválido.") from None
        funcionario_comprador = db.query(Usuario).filter(
            Usuario.id == funcionario_id, Usuario.role == "funcionario", Usuario.ativo == True
        ).first()
        if not funcionario_comprador:
            raise HTTPException(status_code=400, detail="Funcionário inválido.")
    try:
        desconto_manual = Decimal(desconto_manual_percentual.strip().replace(",", ".")) if isinstance(desconto_manual_percentual, str) else Decimal("0")
    except (InvalidOperation, ValueError, AttributeError):
        raise HTTPException(status_code=400, detail="Desconto inválido.") from None
    if not desconto_manual.is_finite() or desconto_manual < 0 or desconto_manual > 100:
        raise HTTPException(status_code=400, detail="Desconto inválido.")
    desconto_percentual = min(Decimal("100"), (Decimal("15") if funcionario_comprador else Decimal("0")) + desconto_manual)
    total_bruto_pix = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    desconto_pix = (total_bruto_pix * desconto_percentual / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total = total_bruto_pix - desconto_pix
    try:
        pontos = int(pontos_resgatar or "0")
        canamaniaco = db.query(Usuario).filter(Usuario.id == int(canamaniaco_id or 0), Usuario.role == "cliente", Usuario.ativo.is_(True)).first() if canamaniaco_id and canamaniaco_id != "0" else None
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Saldo de pontos inválido.") from None
    if pontos < 0 or (pontos and (not canamaniaco or pontos > canamaniaco.pontos)):
        raise HTTPException(status_code=400, detail="Saldo de pontos inválido.")
    if pontos:
        desconto_pontos = Decimal(pontos) / Decimal("100")
        if desconto_pontos >= total:
            raise HTTPException(status_code=400, detail="O resgate de pontos não pode zerar o Pix.")
        total -= desconto_pontos

    if isinstance(valor_pix, str) and valor_pix.strip():
        try:
            valor_solicitado = Decimal(valor_pix.strip().replace(",", "."))
        except InvalidOperation:
            raise HTTPException(status_code=400, detail="Valor Pix inválido.") from None
        if not valor_solicitado.is_finite() or valor_solicitado <= 0 or valor_solicitado > total:
            raise HTTPException(status_code=400, detail="Valor Pix inválido.")
        total = valor_solicitado

    try:
        return JSONResponse(gerar_pix(total), headers={"Cache-Control": "no-store"})
    except ValueError as erro:
        raise HTTPException(status_code=400, detail=str(erro)) from None


@router.post("/finalizar")
def finalizar_venda(
    request: Request,
    carrinho_json: str = Form(...),  # JSON serializado pelo JS
    observacao: str    = Form(""),
    funcionario_comprador_id: str = Form(""),
    desconto_manual_percentual: str = Form(""),
    cortesia: str = Form("false"),
    pix_confirmado: Annotated[str, Form()] = "false",
    canamaniaco_id: str = Form(""),
    pontos_resgatar: str = Form("0"),
    forma_pagamento: str = Form(""),
    forma_pagamento_2: str = Form(""),
    valor_pagamento_1: str = Form(""),
    valor_pagamento_2: str = Form(""),
    filial: str        = Form("Pinheiros"),
    db: Session        = Depends(get_db),
    usuario            = Depends(get_usuario_logado)
):
    """
    Recebe o carrinho como JSON, valida e persiste a venda.

    Formato esperado do carrinho_json:
    [
        {"produto_id": 1, "nome": "Caneta", "preco": 2.50, "quantidade": 3},
        {"produto_id": 2, "nome": "Caderno", "preco": 15.00, "quantidade": 1}
    ]
    """
    if filial not in FILIAIS:
        return RedirectResponse(url="/pdv?erro=filial", status_code=302)
    cortesia_ativa = cortesia.strip().lower() in {"1", "true", "on", "sim"}
    desconto_manual_percentual = desconto_manual_percentual.strip()
    if cortesia_ativa:
        if desconto_manual_percentual:
            return RedirectResponse(url="/pdv?erro=desconto", status_code=302)
        forma_pagamento = "cortesia"
    elif forma_pagamento == "cortesia":
        return RedirectResponse(url="/pdv?erro=desconto", status_code=302)
    if forma_pagamento not in FORMAS_PAGAMENTO:
        return RedirectResponse(url="/pdv?erro=pagamento", status_code=302)
    forma_pagamento_2 = forma_pagamento_2.strip()
    pix_manual_confirmado = pix_confirmado.strip().lower() in {"1", "true", "on", "sim"}
    if not db.info.get("rfid_venda") and not (
        pix_manual_confirmado
        and forma_pagamento == "pix"
        and forma_pagamento_2 == ""
        and usuario.get("role") in {"admin", "funcionario"}
    ):
        return RedirectResponse(url="/pdv?erro=rfid", status_code=302)
    try:
        itens = json.loads(carrinho_json)
    except (json.JSONDecodeError, ValueError):
        return RedirectResponse(url="/pdv?erro=json", status_code=302)

    if not isinstance(itens, list) or not itens:
        return RedirectResponse(url="/pdv?erro=vazio", status_code=302)

    funcionario_comprador = None
    if funcionario_comprador_id.strip():
        try:
            funcionario_id = int(funcionario_comprador_id)
        except (TypeError, ValueError):
            return RedirectResponse(url="/pdv?erro=funcionario", status_code=302)
        funcionario_comprador = db.query(Usuario).filter(
            Usuario.id == funcionario_id, Usuario.role == "funcionario", Usuario.ativo == True
        ).first()
        if not funcionario_comprador:
            return RedirectResponse(url="/pdv?erro=funcionario", status_code=302)
    try:
        desconto_manual = Decimal(desconto_manual_percentual.replace(",", ".")) if desconto_manual_percentual else Decimal("0")
    except (InvalidOperation, ValueError, AttributeError):
        return RedirectResponse(url="/pdv?erro=desconto", status_code=302)
    if (
        not desconto_manual.is_finite()
        or desconto_manual < 0
        or desconto_manual > 100
        or desconto_manual != desconto_manual.quantize(Decimal("0.01"))
    ):
        return RedirectResponse(url="/pdv?erro=desconto", status_code=302)
    desconto_percentual = Decimal("100") if cortesia_ativa else min(
        Decimal("100"), (Decimal("15") if funcionario_comprador else Decimal("0")) + desconto_manual
    )

    canamaniaco = None
    pontos_usados = 0
    try:
        pontos_usados = int(pontos_resgatar or "0")
        if pontos_usados < 0:
            raise ValueError()
        if canamaniaco_id.strip() and canamaniaco_id.strip() != "0":
            canamaniaco = db.query(Usuario).filter(Usuario.id == int(canamaniaco_id), Usuario.role == "cliente", Usuario.ativo.is_(True)).with_for_update().first()
            if not canamaniaco:
                raise ValueError()
        elif pontos_usados:
            raise ValueError()
    except (ValueError, TypeError):
        return RedirectResponse(url="/pdv?erro=pontos", status_code=302)

    # ── Valida estoque e calcula totais ──────────────────────
    total_bruto = 0.0
    itens_validados = []
    quantidades_por_produto = {}
    quantidades_por_variacao = {}

    for item in itens:
        if not isinstance(item, dict):
            return RedirectResponse(url="/pdv?erro=json", status_code=302)

        try:
            produto_id = int(item.get("produto_id"))
        except (TypeError, ValueError):
            return RedirectResponse(url="/pdv?erro=produto_inexistente", status_code=302)

        if produto_id <= 0:
            return RedirectResponse(url="/pdv?erro=produto_inexistente", status_code=302)

        produto = (
            db.query(Produto)
            .join(Categoria, Produto.categoria_id == Categoria.id)
            .filter(Produto.id == produto_id, Produto.ativo == True, func.lower(Categoria.nome).in_(CATEGORIAS_PDV))
            .with_for_update()
            .first()
        )

        if not produto:
            return RedirectResponse(
                url=f"/pdv?erro=produto_inexistente&id={produto_id}",
                status_code=302
            )

        try:
            qtd = int(item["quantidade"])
        except (KeyError, TypeError, ValueError):
            return RedirectResponse(url="/pdv?erro=quantidade", status_code=302)

        if qtd <= 0:
            return RedirectResponse(url="/pdv?erro=quantidade", status_code=302)

        saldo_filial = None
        if not produto.eh_consumo:
            garantir_estoque_filiais(db, produto)
            saldo_filial = db.query(EstoqueFilial).filter(
                EstoqueFilial.produto_id == produto.id,
                EstoqueFilial.filial == filial,
            ).with_for_update().first()
            quantidade_total_produto = quantidades_por_produto.get(produto.id, 0) + qtd
            if not saldo_filial or quantidade_total_produto > saldo_filial.quantidade:
                return RedirectResponse(url=f"/pdv?erro=estoque&produto={produto.nome}", status_code=302)
            quantidades_por_produto[produto.id] = quantidade_total_produto
        try:
            tamanho_id = obter_tamanho_id_item(item)
            cor = obter_cor_item(item)
        except ValueError:
            return RedirectResponse(url="/pdv?erro=variacao", status_code=302)

        if False and produto.eh_camiseta and (not tamanho_id or not cor):
            return RedirectResponse(url="/pdv?erro=variacao", status_code=302)

        estoque_tamanho = None
        estoque_variacao = None
        if False and produto.eh_camiseta:
            estoque_variacao = db.query(EstoqueVariacao).filter(
                EstoqueVariacao.produto_id == produto.id,
                EstoqueVariacao.tamanho_id == tamanho_id,
                EstoqueVariacao.cor == cor,
            ).with_for_update().first()
            if estoque_variacao:
                chave_variacao = (produto.id, tamanho_id, cor)
                quantidade_total_variacao = quantidades_por_variacao.get(chave_variacao, 0) + qtd
                if quantidade_total_variacao > estoque_variacao.estoque_atual:
                    return RedirectResponse(url=f"/pdv?erro=estoque_variacao&produto={produto.nome}", status_code=302)
                quantidades_por_variacao[chave_variacao] = quantidade_total_variacao
            else:
                estoque_tamanho = db.query(EstoqueTamanho).filter(
                    EstoqueTamanho.produto_id == produto.id,
                    EstoqueTamanho.tamanho_id == tamanho_id,
                ).with_for_update().first()
                chave_variacao = (produto.id, tamanho_id, None)
                quantidade_total_variacao = quantidades_por_variacao.get(chave_variacao, 0) + qtd
                if not estoque_tamanho or quantidade_total_variacao > estoque_tamanho.estoque_atual:
                    return RedirectResponse(url=f"/pdv?erro=estoque_variacao&produto={produto.nome}", status_code=302)
                quantidades_por_variacao[chave_variacao] = quantidade_total_variacao

        preco_unitario = produto.preco
        subtotal    = preco_unitario * qtd
        total_bruto += subtotal

        itens_validados.append({
            "produto":       produto,
            "quantidade":    qtd,
            "preco":         preco_unitario,
            "produto_nome":  produto.nome,
            "tamanho":       estoque_variacao.tamanho.nome if estoque_variacao else (estoque_tamanho.tamanho.nome if estoque_tamanho else None),
            "cor":           estoque_variacao.cor if estoque_variacao else ("Padrão" if estoque_tamanho else None),
            "estoque_tamanho": estoque_tamanho,
            "estoque_variacao": estoque_variacao,
            "saldo_filial": saldo_filial,
        })

    # ── Calcula desconto e total final
    total_bruto_decimal = Decimal(str(round(total_bruto, 2))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    desconto_valor_decimal = (total_bruto_decimal * desconto_percentual / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    desconto_valor = float(desconto_valor_decimal)
    total_apos_percentual = total_bruto_decimal - desconto_valor_decimal
    valor_pontos = Decimal(pontos_usados) / Decimal("100")
    if pontos_usados > (canamaniaco.pontos if canamaniaco else 0) or (pontos_usados and valor_pontos >= Decimal(str(total_apos_percentual))):
        return RedirectResponse(url="/pdv?erro=pontos", status_code=302)
    total_liquido = float(total_apos_percentual - valor_pontos)
    valor_pagamento_1_db = total_liquido
    valor_pagamento_2_db = None
    if forma_pagamento_2:
        if forma_pagamento_2 not in FORMAS_PAGAMENTO or forma_pagamento_2 == forma_pagamento:
            return RedirectResponse(url="/pdv?erro=pagamento", status_code=302)
        try:
            valor_1 = Decimal(valor_pagamento_1.strip().replace(",", "."))
            valor_2 = Decimal(valor_pagamento_2.strip().replace(",", "."))
            centavos_1 = valor_1.quantize(Decimal("0.01"))
            centavos_2 = valor_2.quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            return RedirectResponse(url="/pdv?erro=pagamento", status_code=302)
        if (
            not valor_1.is_finite() or not valor_2.is_finite()
            or valor_1 != centavos_1 or valor_2 != centavos_2
            or centavos_1 <= 0 or centavos_2 <= 0
            or centavos_1 + centavos_2 != Decimal(str(total_liquido))
        ):
            return RedirectResponse(url="/pdv?erro=pagamento", status_code=302)
        valor_pagamento_1_db = float(centavos_1)
        valor_pagamento_2_db = float(centavos_2)
    elif valor_pagamento_1.strip() or valor_pagamento_2.strip():
        return RedirectResponse(url="/pdv?erro=pagamento", status_code=302)
    # ── Persiste tudo em uma única transação
    marcadores_observacao = []
    if cortesia_ativa:
        marcadores_observacao.append("Cortesia")
    elif desconto_manual is not None and desconto_manual > 0:
        marcadores_observacao.append(f"Desconto manual: {desconto_percentual:g}%")
    if pontos_usados:
        marcadores_observacao.append(f"Pontos resgatados: {pontos_usados}")
    if funcionario_comprador:
        marcadores_observacao.append(f"Compra de funcion\u00e1rio: {funcionario_comprador.nome}")
    if observacao.strip():
        marcadores_observacao.append(observacao.strip())
    observacao = " | ".join(marcadores_observacao)[:255] or None

    pontos_acumulados = int(Decimal(str(total_liquido)).to_integral_value(rounding="ROUND_FLOOR")) if canamaniaco and not cortesia_ativa else 0
    if canamaniaco:
        saldo_atualizado = db.query(Usuario).filter(
            Usuario.id == canamaniaco.id,
            Usuario.role == "cliente",
            Usuario.ativo.is_(True),
            Usuario.pontos >= pontos_usados,
        ).update(
            {Usuario.pontos: Usuario.pontos - pontos_usados + pontos_acumulados},
            synchronize_session=False,
        )
        if saldo_atualizado != 1:
            db.rollback()
            return RedirectResponse(url="/pdv?erro=pontos", status_code=302)

    venda = Venda(
        usuario_id          = usuario.get("id"),
        canamaniaco_id      = canamaniaco.id if canamaniaco else None,
        pontos_resgatados   = pontos_usados,
        pontos_acumulados   = pontos_acumulados,
        desconto_percentual = float(desconto_percentual),
        total_bruto         = float(total_bruto_decimal),
        total_liquido       = total_liquido,
        observacao          = observacao,
        forma_pagamento     = forma_pagamento,
        valor_pagamento_1   = valor_pagamento_1_db,
        forma_pagamento_2   = forma_pagamento_2 or None,
        valor_pagamento_2   = valor_pagamento_2_db,
    )
    db.add(venda)
    db.flush()  # gera o venda.id sem commitar ainda

    for item in itens_validados:
        db.add(ItemVenda(
            venda_id       = venda.id,
            produto_id     = item["produto"].id,
            produto_nome   = item["produto_nome"],
            tamanho        = item["tamanho"],
            cor            = item["cor"],
            quantidade     = item["quantidade"],
            preco_unitario = item["preco"],
        ))
        # Baixa o estoque do produto
        if item["saldo_filial"]:
            quantidade = item["quantidade"]
            baixou = db.query(EstoqueFilial).filter(
                EstoqueFilial.id == item["saldo_filial"].id,
                EstoqueFilial.quantidade >= quantidade,
            ).update(
                {EstoqueFilial.quantidade: EstoqueFilial.quantidade - quantidade},
                synchronize_session=False,
            )
            if baixou != 1:
                db.rollback()
                return RedirectResponse(url=f"/pdv?erro=estoque&produto={item['produto_nome']}", status_code=302)
            db.query(Produto).filter(Produto.id == item["produto"].id).update(
                {Produto.estoque_atual: case(
                    (Produto.estoque_atual >= quantidade, Produto.estoque_atual - quantidade),
                    else_=0,
                )},
                synchronize_session=False,
            )
            if item["estoque_tamanho"]:
                item["estoque_tamanho"].estoque_atual -= item["quantidade"]
            if item["estoque_variacao"]:
                item["estoque_variacao"].estoque_atual -= item["quantidade"]

    db.flush()

    return RedirectResponse(
        url=f"/pdv/venda/{venda.id}?sucesso=ok",
        status_code=302
    )


@router.get("/venda/{venda_id}")
def detalhe_venda(
    venda_id: int,
    request: Request,
    db: Session = Depends(get_db),
    usuario = Depends(get_usuario_logado)
):
    """Comprovante da venda — exibido imediatamente após finalizar."""
    venda = db.query(Venda).filter(Venda.id == venda_id).first()

    if not venda or (usuario.get("role") in {"cliente", "visitante"} and venda.usuario_id != usuario.get("id")):
        raise HTTPException(status_code=404, detail="Comprovante não encontrado.")

    return templates.TemplateResponse(
        request,
        "pdv/comprovante.html",
        {"request": request, "usuario": usuario, "venda": venda}
    )


@router.post("/finalizar-dia")
def finalizar_dia(
    db: Session = Depends(get_db),
    usuario = Depends(get_usuario_logado),
):
    """Fecha manualmente o caixa do dia atual; uma nova ação atualiza o mesmo registro."""
    fechar_dia(db, datetime.now(FUSO_HORARIO).date())
    return RedirectResponse(url="/pdv/historico?dia_finalizado=ok", status_code=303)


@router.get("/historico")
def historico_vendas(
    request: Request,
    db: Session = Depends(get_db),
    usuario = Depends(get_usuario_logado)
):
    """Histórico de todas as vendas — Corrigido para alimentar o modal."""
    vendas = (
        db.query(Venda)
        .order_by(Venda.criado_em.desc())
        .limit(100)
        .all()
    )

    # CORREÇÃO: Buscando os produtos ativos para que o modal nesta página não fique em branco
    produtos = (
        db.query(Produto)
        .filter(Produto.ativo == True)
        .order_by(Produto.nome)
        .all()
    )
    fechamentos = (
        db.query(FechamentoDiario)
        .order_by(FechamentoDiario.data.desc())
        .limit(100)
        .all()
    )
    tamanhos = ordenar_tamanhos(db.query(Tamanho).filter(Tamanho.ativo == True).all())

    return templates.TemplateResponse(
        request,
        "pdv/historico.html",
        {
            "request": request, 
            "usuario": usuario, 
            "vendas": vendas,
            "produtos": produtos,
            "fechamentos": fechamentos,
            "tamanhos": tamanhos,
        }
    )
