from datetime import datetime

from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Table, Text, JSON
)
from sqlalchemy.orm import relationship

from .database import Base


class Rarity(Base):
    __tablename__ = "rarities"

    id = Column(String, primary_key=True)  # comum, incomum, rara, holo, ultra
    label = Column(String, nullable=False)
    color = Column(String, nullable=False)
    chance = Column(Float, nullable=False)  # 0.60, 0.25, 0.10, 0.04, 0.01

    cards = relationship("Card", back_populates="rarity")


collection_cards = Table(
    "collection_cards",
    Base.metadata,
    Column("collection_id", Integer, ForeignKey("collections.id"), primary_key=True),
    Column("card_id", Integer, ForeignKey("cards.id"), primary_key=True),
)


class Card(Base):
    __tablename__ = "cards"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    image = Column(Text, nullable=True)
    rarity_id = Column(String, ForeignKey("rarities.id"), nullable=False)

    rarity = relationship("Rarity", back_populates="cards")
    collections = relationship("Collection", secondary=collection_cards, back_populates="cards")


class Collection(Base):
    __tablename__ = "collections"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    image = Column(Text, nullable=True)
    reward_image = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    cards = relationship("Card", secondary=collection_cards, back_populates="collections")


class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    brand = Column(String, nullable=True)
    category = Column(String, nullable=False)  # miniaturas, itens, pacotes
    price = Column(Float, nullable=False)
    original_price = Column(Float, nullable=True)
    badge = Column(String, nullable=True)
    badge_color = Column(String, nullable=True)
    rating = Column(Float, default=5.0)
    reviews = Column(Integer, default=0)
    description = Column(Text, nullable=True)
    specs = Column(JSON, default=list)  # [{label, value}]
    image = Column(Text, nullable=True)
    images = Column(JSON, default=list)
    miniature_type = Column(String, nullable=True)  # JDM, Outros
    is_pack = Column(Boolean, default=False)
    stock = Column(Integer, nullable=True)  # None = sem controle de estoque

    bonus_card_enabled = Column(Boolean, default=False)
    bonus_card_rarity = Column(String, nullable=True)  # rarity id or "random"

    created_at = Column(DateTime, default=datetime.utcnow)

    pack_config = relationship(
        "PackConfig", back_populates="product", uselist=False, cascade="all, delete-orphan"
    )
    promo = relationship(
        "ProductPromo", uselist=False, cascade="all, delete-orphan",
        foreign_keys="ProductPromo.product_id",
    )


class ProductPromo(Base):
    """Extras de um produto: pacote de uma coleção só, venda com data para acabar
    e pacote de brinde para quem compra o produto."""
    __tablename__ = "product_promos"

    product_id = Column(Integer, ForeignKey("products.id"), primary_key=True)
    collection_id = Column(Integer, ForeignKey("collections.id"), nullable=True)
    sale_ends_at = Column(DateTime, nullable=True)  # UTC
    gift_pack_id = Column(Integer, ForeignKey("products.id"), nullable=True)

    collection = relationship("Collection")
    gift_pack = relationship("Product", foreign_keys=[gift_pack_id])


class PriceLadder(Base):
    """Lote numerado com preço que sobe a cada unidade vendida.
    A unidade n (contando do 0) custa start_price + step * n, até o preço do produto.
    Quantas já foram vendidas sai de total - estoque."""
    __tablename__ = "price_ladders"

    product_id = Column(Integer, ForeignKey("products.id"), primary_key=True)
    start_price = Column(Float, nullable=False)
    step = Column(Float, nullable=False)
    total = Column(Integer, nullable=False)


class CollectionWinner(Base):
    """Coleção com pack exclusivo: só uma pessoa completa. Quem completar
    primeiro fica aqui, e a coleção fecha."""
    __tablename__ = "collection_winners"

    collection_id = Column(Integer, ForeignKey("collections.id"), primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    completed_at = Column(DateTime, default=datetime.utcnow)

    customer = relationship("Customer")


class SeedFlag(Base):
    """Cargas automáticas que já rodaram uma vez e não devem repetir."""
    __tablename__ = "seed_flags"

    name = Column(String, primary_key=True)


class PackConfig(Base):
    __tablename__ = "pack_configs"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), unique=True, nullable=False)
    min_cards = Column(Integer, default=1)
    max_cards = Column(Integer, default=1)
    holo_guaranteed = Column(Boolean, default=False)
    ultra_possible = Column(Boolean, default=True)

    product = relationship("Product", back_populates="pack_config")


class Chamado(Base):
    __tablename__ = "chamados"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    hours = Column(Integer, nullable=False)
    status = Column(String, default="em_andamento")  # em_andamento / concluido
    score = Column(String, nullable=True)  # PÉSSIMO → JDM MASTER
    conta_id = Column(Integer, ForeignKey("contas.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    scheduled_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)

    conta = relationship("Conta")


class Conta(Base):
    __tablename__ = "contas"

    id = Column(Integer, primary_key=True, index=True)
    buyer_name = Column(String, nullable=False)
    transferred = Column(Float, nullable=False, default=0)
    spent = Column(Float, nullable=False, default=0)
    category = Column(String, nullable=False, default="miniatura")
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class AdminUser(Base):
    __tablename__ = "admin_users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    role = Column(String, default="super")  # super | atendente


class Customer(Base):
    __tablename__ = "customers"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    last_name = Column(String, nullable=True)
    email = Column(String, unique=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    plate = Column(String, unique=True, nullable=True)
    phone = Column(String, nullable=True)
    cpf = Column(String, unique=True, nullable=True)
    birth_date = Column(String, nullable=True)
    address_cep = Column(String, nullable=True)
    address_street = Column(String, nullable=True)
    address_number = Column(String, nullable=True)
    address_complement = Column(String, nullable=True)
    address_neighborhood = Column(String, nullable=True)
    address_city = Column(String, nullable=True)
    address_state = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Order(Base):
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    status = Column(String, default="pendente")  # pendente, pago, cancelado
    total = Column(Float, nullable=False)
    attributed_value = Column(Float, nullable=True)  # valor real para ranking (cupom full_discount)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=True)
    customer_email = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    customer = relationship("Customer")
    items = relationship("OrderItem", back_populates="order")


class PaymentCharge(Base):
    """Cobrança aberta na Asaas e até quando ela segura o estoque."""
    __tablename__ = "payment_charges"

    id = Column(Integer, primary_key=True, index=True)
    payment_id = Column(String, unique=True, nullable=False)
    order_ids = Column(String, nullable=False)  # "12,13"
    status = Column(String, default="aberta", index=True)  # aberta, paga, cancelada, revisar
    expires_at = Column(DateTime, nullable=False)


class OrderDelivery(Base):
    """Entrega de um pedido com itens físicos."""
    __tablename__ = "order_deliveries"

    order_id = Column(Integer, ForeignKey("orders.id"), primary_key=True)
    method = Column(String, nullable=True)  # transportadora, "Frete grátis" ou "Retirar na loja"
    price = Column(Float, nullable=True)
    sent_at = Column(DateTime, nullable=True)


class CustomerFavorites(Base):
    """Parte opcional do cadastro: até 5 carros favoritos e o voto no estilo preferido."""
    __tablename__ = "customer_favorites"

    customer_id = Column(Integer, ForeignKey("customers.id"), primary_key=True)
    cars = Column(JSON, nullable=False, default=list)
    style = Column(String, nullable=True)  # jdm | porsche | ferrari | outros


class RaffleDraw(Base):
    """Sorteio de placa feito no admin (lives do Instagram). Quem já ganhou não
    entra nos próximos sorteios enquanto o histórico não for zerado."""
    __tablename__ = "raffle_draws"

    id = Column(Integer, primary_key=True, index=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    plate = Column(String, nullable=False)
    name = Column(String, nullable=False)
    eligible = Column(Integer, nullable=False)  # quantas placas concorriam
    drawn_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class OrderBonus(Base):
    """Cartas de brinde de uma compra: 1 a cada R$ 39,99 em produtos, somando tudo
    (pacotes também). Fica no pedido da compra que recebe as cartas."""
    __tablename__ = "order_bonus"

    order_id = Column(Integer, ForeignKey("orders.id"), primary_key=True)
    cards = Column(Integer, nullable=False, default=0)


class TestOrder(Base):
    """Pedido marcado como teste pelo admin. Guarda o status de antes para desfazer."""
    __tablename__ = "test_orders"

    order_id = Column(Integer, ForeignKey("orders.id"), primary_key=True)
    previous_status = Column(String, nullable=False)


class OrderItem(Base):
    __tablename__ = "order_items"

    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(Integer, ForeignKey("orders.id"), nullable=False)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False)
    quantity = Column(Integer, default=1)
    unit_price = Column(Float, nullable=False)

    order = relationship("Order", back_populates="items")
    pulls = relationship("CardPull", back_populates="order_item")


class CardPull(Base):
    __tablename__ = "card_pulls"

    id = Column(Integer, primary_key=True, index=True)
    order_item_id = Column(Integer, ForeignKey("order_items.id"), nullable=False)
    unit_index = Column(Integer, default=0)  # qual unidade comprada (quando quantity > 1)
    card_id = Column(Integer, ForeignKey("cards.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    order_item = relationship("OrderItem", back_populates="pulls")
    card = relationship("Card")


class CollectionClaim(Base):
    __tablename__ = "collection_claims"

    id = Column(Integer, primary_key=True, index=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    collection_id = Column(Integer, ForeignKey("collections.id"), nullable=False)
    address = Column(Text, nullable=False)
    claimed_at = Column(DateTime, default=datetime.utcnow)

    customer = relationship("Customer")
    collection = relationship("Collection")


class Coupon(Base):
    __tablename__ = "coupons"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String, unique=True, nullable=False, index=True)
    type = Column(String, nullable=False)  # "percent" | "full_discount" | "free_shipping" (legado)
    value = Column(Float, default=0)       # percentual 0-100 para type="percent"
    free_shipping = Column(Boolean, default=False, nullable=True)  # frete grátis independente do tipo
    expires_at = Column(DateTime, nullable=True)  # None = sem expiração
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
