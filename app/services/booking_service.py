"""
Booking Service - Class booking and scheduling management

Handles class creation, booking, cancellation, and
double-booking prevention as specified in requirements.
"""
from datetime import datetime, date, timedelta
from typing import Optional, List, Dict, Any
from uuid import UUID
from sqlalchemy.orm import Session
from sqlalchemy import and_, update
from sqlalchemy.orm import joinedload
from loguru import logger

from app.models.booking import Class, ClassBooking, BookingStatus
from app.models.member import Member
from app.clock import gym_time, gym_wall_time, utc_naive


class BookingService:
    """
    Service for class scheduling and booking management.
    """
    
    def __init__(self, db: Session):
        self.db = db
    
    # ========== Class Management ==========
    
    def create_class(
        self,
        name: str,
        class_type: str,
        trainer_name: str,
        scheduled_at: datetime,
        duration_mins: int = 45,
        capacity: int = 20,
        room: str = None,
        intensity: str = "medium",
        goal_tags: List[str] = None
    ) -> Class:
        """Create a new class session."""
        gym_class = Class(
            name=name,
            class_type=class_type,
            trainer_name=trainer_name,
            scheduled_at=utc_naive(scheduled_at),
            duration_mins=duration_mins,
            capacity=capacity,
            room=room,
            intensity=intensity,
            goal_tags=goal_tags or []
        )
        
        self.db.add(gym_class)
        self.db.commit()
        self.db.refresh(gym_class)
        
        logger.info(f"Created class: {name} at {scheduled_at}")
        return gym_class
    
    def _lock_class(self, class_id: UUID) -> Optional[Class]:
        # A write acquires a row lock on PostgreSQL and a write lock on SQLite.
        self.db.execute(update(Class).where(Class.id == class_id).values(
            booked_count=Class.booked_count
        ))
        return self.db.get(Class, class_id, populate_existing=True)

    def _lock_member(self, member: Member) -> None:
        self.db.execute(update(Member).where(Member.id == member.id).values(
            updated_at=Member.updated_at
        ))

    def get_class(self, class_id: UUID) -> Optional[Class]:
        """Get a class by ID."""
        return self.db.query(Class).filter(Class.id == class_id).first()
    
    def get_upcoming_classes(
        self,
        days: int = 7,
        class_type: str = None,
        goal: str = None
    ) -> List[Class]:
        """Get upcoming classes for the next X days."""
        now = datetime.utcnow()
        end = now + timedelta(days=days)
        
        query = self.db.query(Class).filter(
            and_(
                Class.scheduled_at >= now,
                Class.scheduled_at <= end,
                Class.is_cancelled == False
            )
        )
        
        if class_type:
            query = query.filter(Class.class_type == class_type)
        
        if goal:
            query = query.filter(Class.goal_tags.contains([goal]))
        
        return query.order_by(Class.scheduled_at).all()
    
    def get_classes_for_date(self, target_date: date, class_type: str = None) -> List[Class]:
        """Get all classes for a specific date."""
        start = utc_naive(gym_wall_time(datetime.combine(target_date, datetime.min.time())))
        end = utc_naive(gym_wall_time(datetime.combine(target_date + timedelta(days=1), datetime.min.time())))
        query = self.db.query(Class).filter(
            Class.scheduled_at >= start,
            Class.scheduled_at < end,
            Class.is_cancelled.is_(False),
        )
        if class_type:
            query = query.filter(Class.class_type == class_type)
        return query.order_by(Class.scheduled_at).all()

    def cancel_class(self, class_id: UUID, reason: str = None) -> Optional[Class]:
        # Cancel a class and close all outstanding reservations.
        gym_class = self._lock_class(class_id)
        if not gym_class:
            return None

        gym_class.is_cancelled = True
        gym_class.cancellation_reason = reason
        gym_class.booked_count = 0
        gym_class.waitlist_count = 0
        self.db.query(ClassBooking).filter(
            ClassBooking.class_id == class_id,
            ClassBooking.status.in_([BookingStatus.BOOKED.value, BookingStatus.WAITLIST.value]),
        ).update({
            "status": BookingStatus.CANCELLED.value,
            "cancelled_at": datetime.utcnow(),
            "waitlist_position": None,
        })
        self.db.commit()
        return gym_class

    # ========== Booking Management ==========
    
    def book_class(
        self,
        member: Member,
        class_id: UUID
    ) -> Dict[str, Any]:
        """
        Book a class for a member.
        Returns booking status and waitlist position if applicable.
        
        IMPORTANT: Implements double-booking prevention
        - Cannot book same class twice
        - Cannot book another class at same time slot
        """
        self._lock_member(member)
        gym_class = self._lock_class(class_id)
        if not gym_class:
            return {"success": False, "error": "Class not found"}
        
        if gym_class.is_cancelled:
            return {"success": False, "error": "Class has been cancelled"}
        
        if gym_class.scheduled_at < datetime.utcnow():
            return {"success": False, "error": "Class has already started"}
        
        # Check if already booked for THIS class
        existing = self.db.query(ClassBooking).filter(
            and_(
                ClassBooking.member_id == member.id,
                ClassBooking.class_id == class_id,
                ClassBooking.status.in_([BookingStatus.BOOKED.value, BookingStatus.WAITLIST.value])
            )
        ).first()
        
        if existing:
            return {
                "success": False,
                "error": "Already booked for this class",
                "booking": existing
            }
        
        # ===== DOUBLE BOOKING PREVENTION =====
        # Check if member has another class at the SAME TIME SLOT
        class_start = gym_class.scheduled_at
        class_end = class_start + timedelta(minutes=gym_class.duration_mins)
        
        candidates = self.db.query(ClassBooking).join(Class).options(
            joinedload(ClassBooking.gym_class)
        ).filter(
            ClassBooking.member_id == member.id,
            ClassBooking.status.in_([BookingStatus.BOOKED.value, BookingStatus.WAITLIST.value]),
            Class.is_cancelled.is_(False),
            Class.scheduled_at < class_end,
        ).all()
        conflicting_booking = next((
            booking for booking in candidates
            if booking.gym_class.scheduled_at + timedelta(minutes=booking.gym_class.duration_mins) > class_start
        ), None)

        if conflicting_booking:
            other_class = conflicting_booking.gym_class
            logger.debug("Overlapping class reservation prevented")
            return {
                "success": False,
                "error": f"You already have '{other_class.name}' booked at {gym_time(other_class.scheduled_at).strftime('%I:%M %p')}. Cannot book overlapping classes.",
                "conflict": {
                    "class_name": other_class.name,
                    "time": other_class.scheduled_at.isoformat()
                }
            }
        
        # Determine status (booked or waitlist)
        if gym_class.booked_count < gym_class.capacity:
            status = BookingStatus.BOOKED.value
            gym_class.booked_count += 1
            waitlist_position = None
        else:
            status = BookingStatus.WAITLIST.value
            gym_class.waitlist_count += 1
            waitlist_position = gym_class.waitlist_count
        
        # Create booking
        booking = ClassBooking(
            member_id=member.id,
            class_id=class_id,
            status=status,
            waitlist_position=waitlist_position
        )
        
        self.db.add(booking)
        self.db.commit()
        self.db.refresh(booking)
        
        logger.info("Class reservation saved with status {}", status)
        
        return {
            "success": True,
            "status": status,
            "waitlist_position": waitlist_position,
            "booking": booking,
            "class": gym_class
        }
    
    def cancel_booking(
        self,
        member: Member,
        booking_id: UUID = None,
        class_id: UUID = None
    ) -> Dict[str, Any]:
        """Cancel a booking for a member."""
        self._lock_member(member)
        query = self.db.query(ClassBooking).filter(
            ClassBooking.member_id == member.id,
            ClassBooking.status.in_([BookingStatus.BOOKED.value, BookingStatus.WAITLIST.value]),
        )

        if booking_id:
            query = query.filter(ClassBooking.id == booking_id)
        elif class_id:
            query = query.filter(ClassBooking.class_id == class_id)
        else:
            return {"success": False, "error": "Provide booking_id or class_id"}

        booking = query.first()
        if not booking:
            return {"success": False, "error": "Booking not found"}

        gym_class = self._lock_class(booking.class_id)
        booking = query.populate_existing().first()
        if gym_class.is_cancelled or not booking:
            return {"success": False, "error": "Booking not found"}

        hours_until = (gym_class.scheduled_at - datetime.utcnow()).total_seconds() / 3600
        minimum_hours = 4 if booking.status == BookingStatus.BOOKED.value else 0
        if hours_until < minimum_hours:
            error = "Cannot cancel within 4 hours of class" if minimum_hours else "Class has already started"
            return {"success": False, "error": error}

        was_booked = booking.status == BookingStatus.BOOKED.value
        booking.cancel()
        booking.waitlist_position = None
        self.db.flush()
        if was_booked:
            gym_class.booked_count = max(0, gym_class.booked_count - 1)

        waitlist = self.db.query(ClassBooking).filter(
            ClassBooking.class_id == gym_class.id,
            ClassBooking.status == BookingStatus.WAITLIST.value,
        ).order_by(ClassBooking.waitlist_position, ClassBooking.booked_at, ClassBooking.id).all()
        if was_booked and waitlist:
            promoted = waitlist.pop(0)
            promoted.status = BookingStatus.BOOKED.value
            promoted.waitlist_position = None
            gym_class.booked_count += 1

        for position, queued in enumerate(waitlist, start=1):
            queued.waitlist_position = position
        gym_class.waitlist_count = len(waitlist)
        self.db.commit()
        return {"success": True, "class": gym_class}

    def get_member_bookings(
        self,
        member: Member,
        upcoming_only: bool = True
    ) -> List[Dict[str, Any]]:
        """Get all bookings for a member."""
        query = self.db.query(ClassBooking).join(Class).options(joinedload(ClassBooking.gym_class)).filter(
            ClassBooking.member_id == member.id
        )
        
        if upcoming_only:
            query = query.filter(
                and_(
                    Class.scheduled_at >= datetime.utcnow(),
                    Class.is_cancelled.is_(False),
                    ClassBooking.status.in_([BookingStatus.BOOKED.value, BookingStatus.WAITLIST.value])
                )
            )
        
        bookings = query.order_by(Class.scheduled_at).all()
        
        return [
            {
                "booking_id": str(b.id),
                "class_id": str(b.class_id),
                "class_name": b.gym_class.name,
                "class_type": b.gym_class.class_type,
                "trainer": b.gym_class.trainer_name,
                "scheduled_at": b.gym_class.scheduled_at.isoformat(),
                "room": b.gym_class.room,
                "status": b.status,
                "waitlist_position": b.waitlist_position
            }
            for b in bookings
        ]
    
    def mark_attendance(self, class_id: UUID, booking_id: UUID, attended: bool = True):
        # Mark a started class reservation as attended or no-show.
        gym_class = self._lock_class(class_id)
        if not gym_class or gym_class.is_cancelled or gym_class.scheduled_at > datetime.utcnow():
            return None
        booking = self.db.query(ClassBooking).filter(
            ClassBooking.id == booking_id,
            ClassBooking.class_id == class_id,
            ClassBooking.status.in_([
                BookingStatus.BOOKED.value, BookingStatus.ATTENDED.value, BookingStatus.NO_SHOW.value,
            ]),
        ).first()
        if not booking:
            return None

        if attended and booking.status != BookingStatus.ATTENDED.value:
            booking.mark_attended()
        elif not attended:
            booking.mark_no_show()
            booking.attended_at = None
        self.db.commit()
        return booking

    # ========== WhatsApp Formatting ==========
    
    def format_classes_for_whatsapp(self, classes: List[Class], date_str: str = None) -> str:
        """Format class list for WhatsApp message."""
        if not classes:
            return f"No classes scheduled{' for ' + date_str if date_str else ' for the coming days'}."
        
        lines = [f"🗓️ *Classes{' on ' + date_str if date_str else ' Coming Up'}*", ""]
        
        current_date = None
        for c in classes:
            class_date = gym_time(c.scheduled_at).date()
            if class_date != current_date:
                current_date = class_date
                lines.append(f"📅 *{class_date.strftime('%A, %b %d')}*")
            
            time_str = gym_time(c.scheduled_at).strftime("%I:%M %p").lstrip("0")
            slots = c.available_slots
            slots_text = f"✅ {slots} spots" if slots > 0 else "🔴 Waitlist"
            
            lines.append(f"  {time_str} - *{c.name}*")
            lines.append(f"    👤 {c.trainer_name} | {c.duration_mins}min | {slots_text}")
            lines.append("")
        
        lines.append("Reply with class name or time to book!")
        return "\n".join(lines)
    
    def format_booking_confirmation(self, result: Dict) -> str:
        """Format booking confirmation for WhatsApp."""
        if not result["success"]:
            return f"❌ Couldn't book: {result['error']}"
        
        gym_class = result["class"]
        status = result["status"]
        
        if status == BookingStatus.BOOKED.value:
            lines = [
                "✅ *Booking Confirmed!*",
                "",
                f"📍 *{gym_class.name}*",
                f"📅 {gym_time(gym_class.scheduled_at).strftime('%A, %B %d')}",
                f"⏰ {gym_time(gym_class.scheduled_at).strftime('%I:%M %p').lstrip('0')}",
                f"👤 Trainer: {gym_class.trainer_name}",
                f"🏠 Room: {gym_class.room or 'Main Floor'}",
                "",
                "Reply *cancel* to cancel this booking."
            ]
        else:
            position = result["waitlist_position"]
            lines = [
                "⏳ *Added to Waitlist*",
                "",
                f"📍 *{gym_class.name}*",
                f"📅 {gym_time(gym_class.scheduled_at).strftime('%A, %B %d')}",
                f"⏰ {gym_time(gym_class.scheduled_at).strftime('%I:%M %p').lstrip('0')}",
                "",
                f"You're #{position} on the waitlist.",
                "Reply *my bookings* to check for updates.",
                "",
                "Reply *cancel* to leave the waitlist."
            ]
        
        return "\n".join(lines)
    
    def format_member_bookings(self, bookings: List[Dict]) -> str:
        """Format member's upcoming bookings."""
        if not bookings:
            return "You don't have any upcoming class bookings.\n\nSend *classes* to see the schedule!"
        
        lines = ["📅 *Your Upcoming Bookings*", ""]
        
        for b in bookings[:5]:  # Show max 5
            dt = datetime.fromisoformat(b["scheduled_at"])
            time_str = gym_time(dt).strftime("%a, %b %d at %I:%M %p").lstrip("0")
            status_emoji = "✅" if b["status"] == "booked" else "⏳"
            
            lines.append(f"{status_emoji} *{b['class_name']}*")
            lines.append(f"   {time_str}")
            lines.append(f"   👤 {b['trainer']}")
            lines.append("")
        
        if len(bookings) > 5:
            lines.append(f"... and {len(bookings) - 5} more")
        
        lines.append("Reply *cancel* to cancel a booking.")
        return "\n".join(lines)
    
    # ========== Analytics ==========
    
    def get_utilization_stats(self, days: int = 7) -> Dict[str, Any]:
        """Get class utilization statistics."""
        cutoff = datetime.utcnow() - timedelta(days=days)
        
        classes = self.db.query(Class).filter(
            and_(
                Class.scheduled_at >= cutoff,
                Class.scheduled_at < datetime.utcnow(),
                Class.is_cancelled == False
            )
        ).all()
        
        if not classes:
            return {"total_classes": 0, "avg_utilization": 0}
        
        total_capacity = sum(c.capacity for c in classes)
        total_booked = sum(c.booked_count for c in classes)
        
        # By class type
        by_type = {}
        for c in classes:
            if c.class_type not in by_type:
                by_type[c.class_type] = {"capacity": 0, "booked": 0}
            by_type[c.class_type]["capacity"] += c.capacity
            by_type[c.class_type]["booked"] += c.booked_count
        
        for ct in by_type:
            by_type[ct]["utilization"] = round(
                (by_type[ct]["booked"] / by_type[ct]["capacity"]) * 100, 1
            ) if by_type[ct]["capacity"] > 0 else 0
        
        return {
            "total_classes": len(classes),
            "total_capacity": total_capacity,
            "total_booked": total_booked,
            "avg_utilization": round((total_booked / total_capacity) * 100, 1) if total_capacity > 0 else 0,
            "by_type": by_type
        }
