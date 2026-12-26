"""跨进程一致的会话存储。只在短事务内锁租户，不在等待模型时占用数据库连接。"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Float,
    Index,
    Integer,
    String,
    Text,
    create_engine,
    delete,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from mewcode.evolution.preferences import PreferenceEdits, Preferences, private

from .assistant import Answer, Chat
from .followup import public_focus


class ServiceError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message
        super().__init__(message)


@dataclass(frozen=True)
class Owner:
    tenant: str
    user: str


class Base(DeclarativeBase):
    pass


class Meter(Base):
    __tablename__ = "web_tenant_usage"
    tenant: Mapped[str] = mapped_column(String(96), primary_key=True)
    minute: Mapped[int] = mapped_column(Integer)
    used: Mapped[int] = mapped_column(Integer)


class Scoped:
    tenant: Mapped[str] = mapped_column(String(96), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(96), primary_key=True)

    @classmethod
    def owned(cls, who: Owner):
        return (cls.tenant == who.tenant) & (cls.user_id == who.user)


class Active(Scoped, Base):
    __tablename__ = "web_active"
    request_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    nonce: Mapped[str] = mapped_column(String(36))
    chat_id: Mapped[str] = mapped_column(String(36))
    expires: Mapped[float] = mapped_column(Float)


class PreferenceGuard(Scoped, Base):
    """仅在用户更新偏好时有未完成的请求才写入，随原请求租约回收。"""

    __tablename__ = "web_preference_guards"
    nonce: Mapped[str] = mapped_column(String(36), primary_key=True)
    expires: Mapped[float] = mapped_column(Float)
    fields: Mapped[list[str]] = mapped_column(JSON)


class Profile(Scoped, Base):
    __tablename__ = "web_preferences"
    payload: Mapped[dict] = mapped_column(JSON)


class Entry(Scoped, Base):
    __tablename__ = "web_turns"
    __table_args__ = (
        Index("web_chat_order", "tenant", "user_id", "chat_id", "created"),
    )
    request_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    chat_id: Mapped[str] = mapped_column(String(36))
    created: Mapped[float] = mapped_column(Float)
    question: Mapped[str] = mapped_column(Text)
    image_count: Mapped[int] = mapped_column(Integer)
    result: Mapped[dict] = mapped_column(JSON)

    def response(self):
        return {
            **self.result,
            "request_id": self.request_id,
            "conversation_id": self.chat_id,
        }


@dataclass
class Ticket:
    owner: Owner
    request: str
    conversation: str
    nonce: str = field(default_factory=lambda: str(uuid4()))
    history: list[dict] = field(default_factory=list)
    preferences: Preferences = field(default_factory=Preferences)
    cached: dict | None = None
    search_focus: str = ""
    earlier: tuple[str, ...] = ()


def fingerprint(chat: Chat) -> str:
    # 显式给定搜索选项会覆盖模型参数，即便该值恰好等于默认值。
    payload = chat.model_dump_json()
    if chat.search_options.model_fields_set:
        payload += "|" + ",".join(sorted(chat.search_options.model_fields_set))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class Store:
    def __init__(self, database: str, rpm: int, concurrency: int):
        self.rpm, self.concurrency = rpm, concurrency
        self.engine = create_engine(database, pool_pre_ping=True, hide_parameters=True)
        self.session = sessionmaker(self.engine, expire_on_commit=False)
        if self.engine.dialect.name not in {"sqlite", "postgresql"}:
            raise ValueError("请配置 SQLite 或 PostgreSQL")
        Base.metadata.create_all(self.engine)

    @staticmethod
    def _lock(db: Session, who: Owner) -> Meter:
        # SQLite 的 INSERT 先取得写锁。PostgreSQL 使用行锁，互不阻塞其他租户。
        insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
        create = insert(Meter).values(tenant=who.tenant, minute=0, used=0)
        db.execute(create.on_conflict_do_nothing(index_elements=[Meter.tenant]))
        row = db.scalar(
            select(Meter).where(Meter.tenant == who.tenant).with_for_update()
        )
        now = time.time()
        db.execute(
            delete(Active).where(Active.tenant == who.tenant, Active.expires <= now)
        )
        db.execute(
            delete(PreferenceGuard).where(
                PreferenceGuard.tenant == who.tenant, PreferenceGuard.expires <= now
            )
        )
        return row

    @staticmethod
    def _protect(
        db: Session,
        who: Owner,
        fields: set[str],
        earlier: tuple[str, ...] | None = None,
    ) -> None:
        # 租户锁内只给尚未完成的旧请求加标记。取消、重试和稍后提交的新请求互不影响。
        if not fields or earlier == ():
            return
        query = select(Active).where(Active.owned(who), Active.chat_id != "")
        if earlier is not None:
            query = query.where(Active.nonce.in_(earlier))
        for active in db.scalars(query.with_for_update()):
            key = {"tenant": who.tenant, "user_id": who.user, "nonce": active.nonce}
            marker = db.get(PreferenceGuard, key)
            if marker is None:
                db.add(
                    PreferenceGuard(
                        **key, expires=active.expires, fields=sorted(fields)
                    )
                )
            else:
                marker.fields = sorted(fields.union(marker.fields))

    @staticmethod
    def _guard(db: Session, ticket: Ticket) -> list[str]:
        who = ticket.owner
        key = {"tenant": who.tenant, "user_id": who.user, "nonce": ticket.nonce}
        marker = db.get(PreferenceGuard, key)
        if marker is None:
            return []
        db.delete(marker)
        return marker.fields

    @staticmethod
    def _profile(db: Session, who: Owner) -> Preferences:
        data = db.get(Profile, (who.tenant, who.user))
        return Preferences.model_validate(data.payload) if data else Preferences()

    @staticmethod
    def _entries(
        db: Session, who: Owner, ident: str, limit=100, offset=0
    ) -> list[Entry]:
        rows = db.scalars(
            select(Entry)
            .where(Entry.owned(who), Entry.chat_id == ident)
            .order_by(Entry.created.desc(), Entry.request_id.desc())
            .offset(offset)
            .limit(limit)
        ).all()
        if not rows and offset == 0:
            raise ServiceError(404, "会话不存在")
        return list(reversed(rows))

    def reserve(self, who: Owner, chat: Chat | None = None) -> Ticket:
        rid = str(chat.request_id) if chat else str(uuid4())
        cid = str(chat.conversation_id or uuid4()) if chat else ""
        ticket = Ticket(who, rid, cid)
        with self.session.begin() as db:
            usage = self._lock(db, who)
            key = {"tenant": who.tenant, "user_id": who.user, "request_id": rid}
            if chat and (entry := db.get(Entry, key)):
                if entry.fingerprint != fingerprint(chat):
                    raise ServiceError(409, "请求编号已用于不同内容")
                ticket.cached = entry.response()
                return ticket
            if db.get(Active, key):
                raise ServiceError(409, "请求正在处理")
            if chat and chat.conversation_id:
                entries = self._entries(db, who, cid, limit=10)
                if db.scalar(
                    select(Active).where(Active.owned(who), Active.chat_id == cid)
                ):
                    raise ServiceError(409, "当前会话正在生成回答")
                if not chat.temporary and not chat.images and chat.search != "off":
                    ticket.search_focus = public_focus(
                        chat.message,
                        [
                            (e.question, e.result, bool(e.image_count))
                            for e in entries[-4:]
                        ],
                    )
                for entry in entries:
                    question = entry.question
                    if entry.image_count:
                        question += (
                            f"\n[此前有 {entry.image_count} 张图片，未保存图片原件]"
                        )
                    ticket.history.extend(
                        [
                            {"role": "user", "content": question[:1600]},
                            {
                                "role": "assistant",
                                "content": entry.result["answer"][:2200],
                            },
                        ]
                    )
            now = time.time()
            minute = int(now // 60)
            if usage.minute != minute:
                usage.used, usage.minute = 0, minute
            count = db.scalar(
                select(func.count())
                .select_from(Active)
                .where(Active.tenant == who.tenant)
            )
            if usage.used >= self.rpm or count >= self.concurrency:
                raise ServiceError(429, "租户请求额度或并发数已达上限")
            usage.used += 1
            if count and chat and not chat.temporary:
                # 只记当时已存在的请求，避免跨主机依赖墙钟来比较先后顺序。
                ticket.earlier = tuple(
                    db.scalars(
                        select(Active.nonce).where(
                            Active.owned(who), Active.chat_id != ""
                        )
                    )
                )
            db.add(
                Active(
                    tenant=who.tenant,
                    user_id=who.user,
                    request_id=rid,
                    chat_id=cid,
                    nonce=ticket.nonce,
                    expires=now + 180,
                )
            )
            if chat and not chat.temporary:
                ticket.preferences = self._profile(db, who)
        return ticket

    @staticmethod
    def _claim(ticket: Ticket):
        return (
            Active.owned(ticket.owner)
            & (Active.request_id == ticket.request)
            & (Active.nonce == ticket.nonce)
        )

    def release(self, ticket: Ticket) -> None:
        with self.session.begin() as db:
            db.execute(delete(Active).where(self._claim(ticket)))
            if ticket.conversation:
                self._guard(db, ticket)

    def finish(self, ticket: Ticket, chat: Chat, result: Answer) -> dict:
        who = ticket.owner
        payload = result.model_dump(mode="json")
        with self.session.begin() as db:
            self._lock(db, who)
            removed = db.execute(delete(Active).where(self._claim(ticket)))
            if removed.rowcount != 1:
                raise ServiceError(409, "请求已过期，请重试")
            protected = self._guard(db, ticket)
            if chat.temporary:
                return {
                    **payload,
                    "request_id": ticket.request,
                    "conversation_id": None,
                }
            entry = Entry(
                tenant=who.tenant,
                user_id=who.user,
                request_id=ticket.request,
                fingerprint=fingerprint(chat),
                chat_id=ticket.conversation,
                created=time.time(),
                question=chat.message,
                image_count=len(chat.images),
                result=payload,
            )
            db.add(entry)
            if not private(chat.message):
                prefs = self._profile(db, who)
                before = prefs.model_dump(mode="json")
                scope = (
                    "vision"
                    if chat.images
                    else "search"
                    if result.search_calls
                    else None
                )
                edits = PreferenceEdits(protected)
                prefs.observe(chat.message, ticket.request, scope, edits=edits)
                self._protect(db, who, edits.committed, ticket.earlier)
                after = prefs.model_dump(mode="json")
                if before != after:
                    db.merge(
                        Profile(tenant=who.tenant, user_id=who.user, payload=after)
                    )
            return entry.response()

    def conversations(self, who: Owner, offset: int, limit: int):
        with self.session() as db:
            latest = func.max(Entry.created)
            rows = db.execute(
                select(Entry.chat_id, latest, func.count())
                .where(Entry.owned(who))
                .group_by(Entry.chat_id)
                .order_by(latest.desc(), Entry.chat_id)
                .offset(offset)
                .limit(limit)
            )
            return [
                {"conversation_id": k, "updated_at": at, "turns": n}
                for k, at, n in rows
            ]

    def history(self, who: Owner, ident: str, offset: int, limit: int):
        with self.session() as db:
            return [
                {
                    **e.response(),
                    "message": e.question,
                    "image_count": e.image_count,
                    "created_at": e.created,
                }
                for e in self._entries(db, who, ident, limit, offset)
            ]

    def remove(self, who: Owner, ident: str) -> None:
        with self.session.begin() as db:
            self._lock(db, who)
            if db.scalar(
                select(Active).where(Active.owned(who), Active.chat_id == ident)
            ):
                raise ServiceError(409, "请等待当前生成结束")
            if not db.execute(
                delete(Entry).where(Entry.owned(who), Entry.chat_id == ident)
            ).rowcount:
                raise ServiceError(404, "会话不存在")

    def preferences(self, who: Owner):
        with self.session() as db:
            return self._profile(db, who).confirmed

    def update_preferences(
        self, who: Owner, scope: str, changes: dict[str, str | None]
    ):
        with self.session.begin() as db:
            self._lock(db, who)
            prefs = self._profile(db, who)
            try:
                prefs.update(scope, changes)
            except ValueError:
                raise ServiceError(422, "偏好名称或取值不受支持") from None
            self._protect(db, who, {f"{scope}/{key}" for key in changes})
            db.merge(
                Profile(
                    tenant=who.tenant,
                    user_id=who.user,
                    payload=prefs.model_dump(mode="json"),
                )
            )
            return prefs.confirmed

    def forget(self, who: Owner):
        with self.session.begin() as db:
            self._lock(db, who)
            self._protect(db, who, {"*/*"})
            db.execute(delete(Profile).where(Profile.owned(who)))
