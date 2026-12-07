"""Link course registers when the name, date of birth and employer all match."""
from __future__ import annotations

from django.db import connection, transaction
from django.utils import timezone


def delegate_name_key(name: str) -> str:
    return " ".join((name or "").split()).casefold()


def delegate_for_register(register):
    """
    Return the delegate for this register.
    The same name, date of birth and employer share one record.
    A different employer stays separate until someone confirms it is the same person.
    After that confirmation, a later course at either employer links automatically.
    """
    from ..models import Delegate, DelegateRegister

    business_id = register.booking_day.booking.business_id
    key = delegate_name_key(register.name)
    people = [
        person
        for person in Delegate.objects.filter(
            date_of_birth=register.date_of_birth,
            merged_into__isnull=True,
        )
        if delegate_name_key(person.name) == key
    ]
    for person in people:
        if person.business_id == business_id:
            return person.canonical

    if people:
        already = set(
            DelegateRegister.objects.filter(
                delegate__in=people,
                booking_day__booking__business_id=business_id,
            ).values_list("delegate_id", flat=True)
        )
        for person in people:
            if person.pk in already:
                return person.canonical

    return Delegate.objects.create(
        name=register.name,
        date_of_birth=register.date_of_birth,
        business_id=business_id,
    )


def latest_employer(delegate):
    """Business from this person's most recent course, or the stored employer."""
    from ..models import DelegateRegister

    register = (
        DelegateRegister.objects.filter(delegate=delegate)
        .select_related("booking_day__booking__business")
        .order_by("-booking_day__date", "-pk")
        .first()
    )
    if register and register.booking_day_id and register.booking_day.booking.business_id:
        return register.booking_day.booking.business
    return delegate.business


def _set_latest_business(delegate):
    business = latest_employer(delegate)
    business_id = business.pk if business else None
    if business_id and delegate.business_id != business_id:
        from ..models import Delegate

        Delegate.objects.filter(pk=delegate.pk).update(
            business_id=business_id,
            updated_at=timezone.now(),
        )
        delegate.business_id = business_id
        delegate.business = business


def _retarget_exam_attempts(absorb_id: int, keep_id: int) -> None:
    with connection.cursor() as cursor:
        try:
            description = connection.introspection.get_table_description(
                cursor, "training_examattempt"
            )
        except Exception:
            return
        if not any(col.name == "delegate_id" for col in description):
            return
        cursor.execute(
            "UPDATE training_examattempt SET delegate_id = %s WHERE delegate_id = %s",
            [keep_id, absorb_id],
        )


@transaction.atomic
def merge_delegates(*, keep, absorb, user=None, reason="", register=None):
    """
    Move every course from absorb onto keep, then hide absorb from the list.
    keep is the record that remains.
    """
    from ..models import Delegate, DelegateIdentityEvent, DelegateRegister

    keep = keep.canonical
    absorb = absorb.canonical
    if keep.pk == absorb.pk:
        return keep

    absorbed_public_id = absorb.public_id
    DelegateRegister.objects.filter(delegate_id=absorb.pk).update(delegate_id=keep.pk)
    _retarget_exam_attempts(absorb.pk, keep.pk)
    Delegate.objects.filter(merged_into_id=absorb.pk).update(merged_into_id=keep.pk)
    Delegate.objects.filter(pk=absorb.pk).update(
        merged_into_id=keep.pk,
        updated_at=timezone.now(),
    )
    absorb.merged_into_id = keep.pk
    _set_latest_business(keep)
    DelegateIdentityEvent.objects.create(
        delegate=keep,
        other_delegate_id=absorb.pk,
        register=register if getattr(register, "pk", None) else None,
        action=DelegateIdentityEvent.Action.MERGED,
        reason=reason,
        created_by=user if getattr(user, "is_authenticated", False) else None,
        details={
            "kept_public_id": keep.public_id,
            "absorbed_public_id": absorbed_public_id,
        },
    )
    return keep


def dismiss_employer_match(*, delegate, other, user=None, register=None):
    """Remember that these two records are different people."""
    from ..models import DelegateIdentityEvent

    delegate = delegate.canonical
    other = other.canonical
    if delegate.pk == other.pk:
        return
    DelegateIdentityEvent.objects.create(
        delegate=delegate,
        other_delegate=other,
        register=register if getattr(register, "pk", None) else None,
        action=DelegateIdentityEvent.Action.CREATED_DESPITE_MATCH,
        reason="Confirmed these are different people.",
        created_by=user if getattr(user, "is_authenticated", False) else None,
        details={
            "delegate_public_id": delegate.public_id,
            "other_public_id": other.public_id,
        },
    )


def _dismissed_pairs(delegate_ids):
    from django.db.models import Q

    from ..models import DelegateIdentityEvent

    if not delegate_ids:
        return set()
    rows = DelegateIdentityEvent.objects.filter(
        action=DelegateIdentityEvent.Action.CREATED_DESPITE_MATCH,
    ).filter(
        Q(delegate_id__in=delegate_ids) | Q(other_delegate_id__in=delegate_ids)
    ).values_list("delegate_id", "other_delegate_id")
    pairs = set()
    for left, right in rows:
        if left and right:
            pairs.add(frozenset((left, right)))
    return pairs


def people_with_same_name_and_dob(delegate):
    """Other current records with this name and date of birth."""
    from ..models import Delegate

    delegate = delegate.canonical
    key = delegate_name_key(delegate.name)
    return [
        person
        for person in Delegate.objects.filter(
            date_of_birth=delegate.date_of_birth,
            merged_into__isnull=True,
        )
        .exclude(pk=delegate.pk)
        .select_related("business")
        .order_by("name", "id")
        if delegate_name_key(person.name) == key
    ]


def pending_employer_checks(registers):
    """
    Name and date of birth match a record at a different employer,
    and nobody has yet said whether they are the same person.
    One row per pair, even when the person is on several days of the course.
    """
    from ..models import Delegate

    chosen = {}
    for register in registers:
        if register.delegate_id and register.name and register.date_of_birth:
            chosen.setdefault(register.delegate_id, register)
    if not chosen:
        return []

    people = {
        person.pk: person
        for person in Delegate.objects.filter(
            pk__in=chosen,
            merged_into__isnull=True,
        ).select_related("business")
    }
    if not people:
        return []

    dismissed = _dismissed_pairs(list(people))
    dates = {person.date_of_birth for person in people.values()}
    pool = [
        person
        for person in Delegate.objects.filter(
            date_of_birth__in=dates,
            merged_into__isnull=True,
        ).select_related("business")
    ]
    by_identity = {}
    for person in pool:
        by_identity.setdefault((delegate_name_key(person.name), person.date_of_birth), []).append(person)

    checks = []
    seen = set()
    for delegate_id, register in chosen.items():
        person = people.get(delegate_id)
        if not person:
            continue
        this_business = register.booking_day.booking.business
        others = by_identity.get((delegate_name_key(person.name), person.date_of_birth), [])
        for other in others:
            if other.pk == person.pk:
                continue
            pair = frozenset((person.pk, other.pk))
            if pair in dismissed or pair in seen:
                continue
            if other.business_id and this_business and other.business_id == this_business.pk:
                continue
            seen.add(pair)
            checks.append(
                {
                    "register_id": register.pk,
                    "delegate_id": person.pk,
                    "name": person.name,
                    "dob": person.date_of_birth,
                    "this_employer": this_business.name if this_business else "this employer",
                    "other_id": other.pk,
                    "other_public_id": other.public_id or "",
                    "other_employer": other.business.name if other.business_id else "another employer",
                    "pair_key": f"{person.pk}-{other.pk}",
                }
            )
    checks.sort(key=lambda row: (row["name"].casefold(), row["other_employer"].casefold()))
    return checks
