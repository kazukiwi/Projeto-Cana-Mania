import base64
import json
from datetime import datetime
from io import BytesIO
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from app.auth import get_admin
from app.database import get_db
from app.models.pedido_cliente import PedidoCliente
from app.models.rfid import OperacaoRFID
from app.models.usuario import Usuario
from app.services.rfid_service import RFIDError, obter_rfid
from app.services.qr_pagamento import qr_pagamento

router = APIRouter(tags=["Pedidos de clientes"])
templates = Jinja2Templates(directory="app/templates")
FALHAS_PAGAMENTO = {"negado_saldo_insuficiente", "expirado", "erro_comunicacao", "cancelado", "erro"}
AVISOS_PAGAMENTO = {
    "pedido_nao_chamado": "Chame o cliente antes de iniciar o pagamento.",
    "cliente_inativo": "A conta deste cliente está inativa. Reative a conta para continuar.",
    "pagamento_ja_iniciado": "Este pedido já tem um pagamento em andamento. Confira o status abaixo.",
    "pix_config": "Pix não configurado. Configure PIX_CHAVE, PIX_NOME_RECEBEDOR e PIX_CIDADE no .env.",
    "maquininha": "Não foi possível iniciar na maquininha. Verifique se este cliente já tem uma operação aguardando e tente novamente.",
}

@router.get("/admin/pedidos-clientes")
def listar_pedidos(request: Request, page_abertos: int = 1, page_pagos: int = 1,
                   db: Session = Depends(get_db), usuario=Depends(get_admin)):
    por_pagina = 20
    cartao_aprovado = db.query(OperacaoRFID.operacao_id).filter(
        OperacaoRFID.operacao_id == PedidoCliente.operacao_rfid_id,
        OperacaoRFID.status == "aprovado",
        OperacaoRFID.venda_id.is_not(None),
    ).exists()
    pedido_pago = (PedidoCliente.status == "pago") | cartao_aprovado
    consulta_abertos = db.query(PedidoCliente).filter(~pedido_pago)
    consulta_pagos = db.query(PedidoCliente).filter(pedido_pago)
    total_abertos = consulta_abertos.count()
    total_pagos = consulta_pagos.count()
    total_paginas_abertos = max(1, (total_abertos + por_pagina - 1) // por_pagina)
    total_paginas_pagos = max(1, (total_pagos + por_pagina - 1) // por_pagina)
    page_abertos = min(max(1, page_abertos), total_paginas_abertos)
    page_pagos = min(max(1, page_pagos), total_paginas_pagos)
    pedidos = consulta_abertos.order_by(
        (PedidoCliente.status == "aguardando").desc(), PedidoCliente.criado_em.desc(), PedidoCliente.id.desc()
    ).offset((page_abertos - 1) * por_pagina).limit(por_pagina).all()
    pedidos += consulta_pagos.order_by(PedidoCliente.criado_em.desc(), PedidoCliente.id.desc()).offset(
        (page_pagos - 1) * por_pagina
    ).limit(por_pagina).all()
    for pedido in pedidos:
        pedido.itens = json.loads(pedido.itens_json)
        pedido.pagamento = db.query(OperacaoRFID).filter_by(operacao_id=pedido.operacao_rfid_id).first() if pedido.operacao_rfid_id else None
        pagamento = pedido.pagamento
        pedido.status_exibicao = (
            "pago" if pagamento and pagamento.status == "aprovado" and pagamento.venda_id is not None
            else pedido.status
        )
    aviso = AVISOS_PAGAMENTO.get(request.query_params.get("aviso"))
    return templates.TemplateResponse(request, "pedidos_clientes.html",
        {"request": request, "usuario": usuario, "pedidos": pedidos, "aviso": aviso,
         "page_abertos": page_abertos, "page_pagos": page_pagos, "por_pagina": por_pagina,
         "total_abertos": total_abertos, "total_pagos": total_pagos,
         "total_paginas_abertos": total_paginas_abertos,
         "total_paginas_pagos": total_paginas_pagos})

@router.post("/admin/pedidos-clientes/{codigo}/chamar")
def chamar_cliente(codigo: str, db: Session = Depends(get_db), usuario=Depends(get_admin)):
    pedido = db.query(PedidoCliente).filter_by(codigo=codigo.upper()).first()
    if not pedido:
        raise HTTPException(404, "Pedido nao encontrado.")
    if pedido.status == "aguardando":
        pedido.status = "chamado"
        pedido.chamado_em = datetime.now()
        db.commit()
    return RedirectResponse("/admin/pedidos-clientes", status_code=303)

@router.post("/admin/pedidos-clientes/{codigo}/pagar")
def pagar_pedido_cliente(codigo: str, request: Request, forma_pagamento: str = Form(...),
                        db: Session = Depends(get_db), usuario=Depends(get_admin)):
    pedido = db.query(PedidoCliente).filter_by(codigo=codigo.upper()).with_for_update().first()
    if not pedido:
        raise HTTPException(404, "Pedido nao encontrado.")
    if pedido.status == "pagando":
        anterior = db.query(OperacaoRFID).filter_by(operacao_id=pedido.operacao_rfid_id).first() if pedido.operacao_rfid_id else None
        if anterior and anterior.status in FALHAS_PAGAMENTO:
            pedido.status = "chamado"
            pedido.operacao_rfid_id = None
            pedido.qr_url = None
            db.commit()
        else:
            return RedirectResponse("/admin/pedidos-clientes?aviso=pagamento_ja_iniciado", status_code=303)
    if pedido.status != "chamado":
        return RedirectResponse("/admin/pedidos-clientes?aviso=pedido_nao_chamado", status_code=303)
    if forma_pagamento not in {"debito", "credito", "pix"}:
        raise HTTPException(422, "Forma de pagamento invalida.")
    cliente = db.query(Usuario).filter(Usuario.id == pedido.usuario_id,
        Usuario.role.in_(["cliente", "visitante"]), Usuario.ativo.is_(True)).first()
    if not cliente:
        return RedirectResponse("/admin/pedidos-clientes?aviso=cliente_inativo", status_code=303)

    cliente_ctx = {"id": cliente.id, "nome": cliente.nome, "email": cliente.email, "role": cliente.role}
    itens = json.loads(pedido.itens_json)
    venda_dados = {"carrinho_json": json.dumps([{"produto_id": item["produto_id"], "quantidade": item["quantidade"]} for item in itens]),
        "observacao": "Pedido " + pedido.codigo, "funcionario_comprador_id": "",
        "desconto_manual_percentual": "", "cortesia": "false", "canamaniaco_id": str(cliente.id) if cliente.role == "cliente" else "", "pontos_resgatar": "0", "forma_pagamento": forma_pagamento,
        "forma_pagamento_2": "", "valor_pagamento_1": "", "valor_pagamento_2": "", "filial": pedido.filial}
    total_centavos = round(float(pedido.total) * 100)
    try:
        if forma_pagamento == "pix":
            from app.pix import gerar_pix
            resultado_pix = gerar_pix(pedido.total)
            pedido.qr_url = resultado_pix["copia_cola"]
            pedido.operacao_rfid_id = None
            pedido.status = "pagando"
            resultado = {"id": None, "status": "aguardando_recebimento_pix", **resultado_pix}
        else:
            resultado = obter_rfid().iniciar("pagar", cliente.id, total_centavos, venda_dados, cliente_ctx)
            pedido.operacao_rfid_id = resultado["id"]
        pedido.status = "pagando"
        db.commit()
    except RFIDError as exc:
        db.rollback()
        raise HTTPException(503, str(exc)) from None
    except ValueError:
        db.rollback()
        aviso = "pix_config" if forma_pagamento == "pix" else "maquininha"
        return RedirectResponse(f"/admin/pedidos-clientes?aviso={aviso}", status_code=303)
    return RedirectResponse("/admin/pedidos-clientes", status_code=303)

@router.get("/admin/pedidos-clientes/{codigo}/qr")
def qr_pedido_admin(codigo: str, db: Session = Depends(get_db), usuario=Depends(get_admin)):
    pedido = db.query(PedidoCliente).filter_by(codigo=codigo.upper()).first()
    if not pedido or not pedido.qr_url:
        raise HTTPException(404, "QR Code nao encontrado.")
    import qrcode
    from qrcode.image.svg import SvgPathImage
    imagem = BytesIO()
    qrcode.make(pedido.qr_url, image_factory=SvgPathImage).save(imagem)
    return Response(imagem.getvalue(), media_type="image/svg+xml", headers={"Cache-Control":"no-store"})

@router.post("/admin/pedidos-clientes/{codigo}/confirmar-pix")
def confirmar_pix_pedido_cliente(codigo: str, db: Session = Depends(get_db), usuario=Depends(get_admin)):
    pedido = db.query(PedidoCliente).filter_by(codigo=codigo.upper()).with_for_update().first()
    if not pedido:
        raise HTTPException(404, "Pedido nao encontrado.")
    if pedido.status != "pagando" or not pedido.qr_url:
        raise HTTPException(409, "Este pedido nao aguarda confirmacao de Pix.")

    cliente = db.query(Usuario).filter(
        Usuario.id == pedido.usuario_id,
        Usuario.role.in_(["cliente", "visitante"]),
        Usuario.ativo.is_(True),
    ).first()
    if not cliente:
        raise HTTPException(409, "A conta do cliente nao esta mais ativa.")

    itens = json.loads(pedido.itens_json)
    venda_dados = {
        "carrinho_json": json.dumps([{"produto_id": item["produto_id"], "quantidade": item["quantidade"]} for item in itens]),
        "observacao": "Pedido " + pedido.codigo,
        "funcionario_comprador_id": "",
        "desconto_manual_percentual": "",
        "cortesia": "false",
        "canamaniaco_id": str(cliente.id) if cliente.role == "cliente" else "",
        "pontos_resgatar": "0",
        "forma_pagamento": "pix",
        "forma_pagamento_2": "",
        "valor_pagamento_1": "",
        "valor_pagamento_2": "",
        "filial": pedido.filial,
    }
    cliente_ctx = {"id": cliente.id, "nome": cliente.nome, "email": cliente.email, "role": cliente.role}
    try:
        from app.controllers.pdv_controller import finalizar_venda
        db.info["rfid_venda"] = True
        # A finalização valida e baixa o estoque atomicamente, mesmo com Pix recebido.
        resposta = finalizar_venda(request=None, db=db, usuario=cliente_ctx, **venda_dados)
        if not resposta.headers.get("location", "").startswith("/pdv/venda/"):
            raise ValueError("Nao foi possivel concluir a venda. Confira o estoque.")
        pedido.status = "pago"
        pedido.qr_url = None
        pedido.operacao_rfid_id = None
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    return RedirectResponse("/admin/pedidos-clientes", status_code=303)
