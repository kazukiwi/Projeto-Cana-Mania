# models/venda.py — Cabeçalho da venda e itens
# ============================================================
# Uma Venda tem um cabeçalho (quem comprou, quando, desconto)
# e N ItensVenda (qual produto, quantos, a que preço).
#
# Separamos em duas tabelas para normalizar os dados —
# o mesmo padrão usado em qualquer sistema comercial real.
# ============================================================

from sqlalchemy import Column, Integer, Float, String, Date, DateTime, ForeignKey, Boolean
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.database import Base


class Venda(Base):
    __tablename__ = "vendas"

    id         = Column(Integer, primary_key=True, index=True)

    # Cliente pode ser NULL — venda para "balcão" sem identificação
    cliente_id = Column(
        Integer,
        ForeignKey("clientes.id", ondelete="SET NULL"),
        nullable=True
    )

    # Usuário (operador/admin) que registrou a venda
    usuario_id = Column(
        Integer,
        ForeignKey("usuarios.id", ondelete="SET NULL"),
        nullable=True
    )

    canamaniaco_id = Column(Integer, ForeignKey("usuarios.id", ondelete="SET NULL"), nullable=True)
    pontos_resgatados = Column(Integer, nullable=False, default=0)
    pontos_acumulados = Column(Integer, nullable=False, default=0)

    # Percentual de desconto aplicado — 0.0 ou 10.0
    # Guardamos o valor histórico para não depender do cadastro do cliente
    desconto_percentual = Column(Float, nullable=False, default=0.0)

    # Valores calculados e persistidos para histórico imutável
    # (mesmo que o preço do produto mude, a venda permanece correta)
    total_bruto  = Column(Float, nullable=False, default=0.0)
    total_liquido = Column(Float, nullable=False, default=0.0)

    # Observação opcional do operador
    observacao = Column(String(255), nullable=True)
    forma_pagamento = Column(String(30), nullable=True)
    valor_pagamento_1 = Column(Float, nullable=True)
    forma_pagamento_2 = Column(String(30), nullable=True)
    valor_pagamento_2 = Column(Float, nullable=True)

    criado_em = Column(DateTime, server_default=func.now())

    # Relacionamentos
    cliente = relationship("Cliente", back_populates="vendas")
    usuario = relationship("Usuario", foreign_keys=[usuario_id], backref="vendas")
    canamaniaco = relationship("Usuario", foreign_keys=[canamaniaco_id])
    itens   = relationship(
        "ItemVenda",
        back_populates="venda",
        cascade="all, delete-orphan"  # deleta itens se a venda for deletada
    )

    @property
    def desconto_valor(self) -> float:
        """Valor monetário do desconto."""
        return self.total_bruto - self.total_liquido

    def __repr__(self):
        return f"<Venda id={self.id} total={self.total_liquido}>"


class FechamentoDiario(Base):
    """Resumo imutável por data, atualizado quando o dia é fechado novamente."""

    __tablename__ = "fechamentos_diarios"

    id = Column(Integer, primary_key=True, index=True)
    data = Column(Date, nullable=False, unique=True, index=True)
    total_vendido = Column(Float, nullable=False, default=0.0)
    quantidade_vendas = Column(Integer, nullable=False, default=0)
    fechado_em = Column(DateTime, nullable=False, server_default=func.now())
    fechado_automaticamente = Column(Boolean, nullable=False, default=False)


class ItemVenda(Base):
    __tablename__ = "itens_venda"

    id         = Column(Integer, primary_key=True, index=True)

    venda_id   = Column(
        Integer,
        ForeignKey("vendas.id", ondelete="CASCADE"),
        nullable=False
    )

    produto_id = Column(
        Integer,
        ForeignKey("produtos.id", ondelete="SET NULL"),
        nullable=True
    )

    # Dados históricos — não dependem do produto atual no banco
    produto_nome   = Column(String(150), nullable=False)
    # Tamanho escolhido no momento da venda (quando o produto for uma camiseta).
    # Fica no item para preservar o histórico independentemente do cadastro atual.
    tamanho        = Column(String(10), nullable=True)
    cor            = Column(String(50), nullable=True)
    quantidade     = Column(Integer, nullable=False)
    preco_unitario = Column(Float, nullable=False)   # preço no momento da venda

    @property
    def subtotal(self) -> float:
        return self.quantidade * self.preco_unitario

    # Relacionamentos
    venda   = relationship("Venda", back_populates="itens")
    produto = relationship("Produto", backref="itens_venda")
