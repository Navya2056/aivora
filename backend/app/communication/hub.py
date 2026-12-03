"""Agent-to-agent communication hub: conversations, routing, message history."""

from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import desc

from app.db import SessionLocal
from app.events import bus
from app.models import Conversation, Message


def _pair_key(a: str, b: str) -> str:
    return "|".join(sorted([a, b]))


class CommunicationHub:
    def get_or_create_conversation(self, agent_a: str, agent_b: str) -> Dict[str, Any]:
        db = SessionLocal()
        try:
            convo = (
                db.query(Conversation)
                .filter(
                    ((Conversation.agent_a_id == agent_a) & (Conversation.agent_b_id == agent_b))
                    | ((Conversation.agent_a_id == agent_b) & (Conversation.agent_b_id == agent_a))
                )
                .first()
            )
            if not convo:
                convo = Conversation(agent_a_id=agent_a, agent_b_id=agent_b, created_at=datetime.utcnow(), updated_at=datetime.utcnow())
                db.add(convo)
                db.commit()
                db.refresh(convo)
            db.refresh(convo)
            return self._to_convo(convo)

        finally:
            db.close()

    def send(self, sender_id: str, recipient_id: str, content: str, task_id: Optional[str] = None) -> Dict[str, Any]:
        db = SessionLocal()
        try:
            key = _pair_key(sender_id, recipient_id)
            convo = (
                db.query(Conversation)
                .filter(
                    ((Conversation.agent_a_id == sender_id) & (Conversation.agent_b_id == recipient_id))
                    | ((Conversation.agent_a_id == recipient_id) & (Conversation.agent_b_id == sender_id))
                )
                .first()
            )
            if not convo:
                convo = Conversation(agent_a_id=sender_id, agent_b_id=recipient_id, created_at=datetime.utcnow(), updated_at=datetime.utcnow())
                db.add(convo)
                db.commit()
                db.refresh(convo)

            msg = Message(conversation_id=convo.id, sender_id=sender_id, role="agent", content=content, task_id=task_id, created_at=datetime.utcnow())
            db.add(msg)
            convo.updated_at = datetime.utcnow()
            db.commit()
            db.refresh(convo)
            db.refresh(msg)
            bus.emit(sender_id, "message.sent", f"Message sent to {recipient_id}: {content[:120]}", task_id=task_id)
            return {
                "id": msg.id,
                "conversation_id": convo.id,
                "sender_id": sender_id,
                "recipient_id": recipient_id,
                "content": content,
                "task_id": task_id,
                "created_at": msg.created_at.isoformat() if msg.created_at else None,
            }
        finally:
            db.close()

    def conversations_for(self, agent_id: str) -> List[Dict[str, Any]]:
        db = SessionLocal()
        try:
            if agent_id:
                convos = (
                    db.query(Conversation)
                    .filter((Conversation.agent_a_id == agent_id) | (Conversation.agent_b_id == agent_id))
                    .order_by(Conversation.updated_at.desc())
                    .all()
                )
            else:
                convos = db.query(Conversation).order_by(Conversation.updated_at.desc()).all()
            out = []
            for c in convos:
                msgs = (
                    db.query(Message)
                    .filter(Message.conversation_id == c.id)
                    .order_by(Message.created_at.asc())
                    .all()
                )
                last = msgs[-1] if msgs else None
                out.append(
                    {
                        "id": c.id,
                        "agent_a_id": c.agent_a_id,
                        "agent_b_id": c.agent_b_id,
                        "last_message_at": last.created_at.isoformat() if last else None,
                        "last_message": last.content if last else None,
                    }
                )
            return out
        finally:
            db.close()

    def is_participant(self, conversation_id: str, agent_id: str) -> bool:
        db = SessionLocal()
        try:
            c = db.query(Conversation).filter(Conversation.id == conversation_id).first()
            return bool(c and agent_id in (c.agent_a_id, c.agent_b_id))
        finally:
            db.close()

    def messages(self, conversation_id: str) -> List[Dict[str, Any]]:
        db = SessionLocal()
        try:
            convo = db.query(Conversation).filter(Conversation.id == conversation_id).first()
            if not convo:
                return []
            msgs = (
                db.query(Message)
                .filter(Message.conversation_id == conversation_id)
                .order_by(Message.created_at.asc())
                .all()
            )
            return [
                {
                    "id": m.id,
                    "conversation_id": m.conversation_id,
                    "sender_id": m.sender_id,
                    "role": m.role,
                    "content": m.content,
                    "task_id": m.task_id,
                    "created_at": m.created_at.isoformat() if m.created_at else None,
                }
                for m in msgs
            ]
        finally:
            db.close()

    @staticmethod
    def _to_convo(c: Conversation) -> Dict[str, Any]:
        return {
            "id": c.id,
            "agent_a_id": c.agent_a_id,
            "agent_b_id": c.agent_b_id,
            "last_message_at": None,
            "last_message": None,
        }


hub = CommunicationHub()
