"""The approval engine shared by leave, overtime, adjustments, payroll, bank changes and more.

Modules call :func:`submit` with the object needing approval and listen to the
``approval_decided`` signal to act when it is approved or rejected.
"""

from __future__ import annotations

from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.dispatch import Signal
from django.utils import timezone

from apps.audit.services import log_action
from apps.configuration import services as config
from apps.core.exceptions import InvalidInput, NotAllowed, PermissionRequired

from .models import ApprovalAction, ApprovalChain, ApprovalRequest, ApprovalStep

#: sent with ``request`` and ``status`` ("approved" or "rejected" or "cancelled")
approval_decided = Signal()


def active_chain(request_type: str, on: Any = None) -> ApprovalChain | None:
    on = on or timezone.localdate()
    return (ApprovalChain.objects.filter(request_type=request_type, is_active=True,
                                         effective_from__lte=on)
            .order_by("-effective_from", "-id").first())


def _requester_employee(user: Any) -> Any:
    from apps.employees.models import Employee

    if user is None:
        return None
    return Employee.objects.filter(user=user).first()


@transaction.atomic
def submit(subject: Any, request_type: str, *, by: Any, amount: Any = None, title: str = "",
           employee: Any = None) -> ApprovalRequest:
    """Open an approval request for ``subject`` using the company's active chain."""
    chain = active_chain(request_type)
    steps = list(chain.steps.order_by("order")) if chain else []
    applicable = [s.order for s in steps if s.applies_to(amount)]
    request = ApprovalRequest.objects.create(
        request_type=request_type, chain=chain,
        content_type=ContentType.objects.get_for_model(subject), object_id=str(subject.pk),
        title=title[:200], amount=amount, step_orders=applicable,
        current_step=applicable[0] if applicable else None, requested_by=by,
        requester_employee=employee or _requester_employee(by),
    )
    if not applicable:
        if chain is None and not config.resolve("approvals.auto_approve_without_chain"):
            raise NotAllowed(f"No approval chain is set up for '{request_type}'",
                             code="no_approval_chain", details={"request_type": request_type})
        _finish(request, ApprovalRequest.Status.APPROVED, actor=None,
                action=ApprovalAction.Action.AUTO, note="No approval steps apply")
    log_action("approval.submitted", actor=by, target=request,
               changes={"type": request_type, "steps": applicable})
    return request


def eligible_approver(step: ApprovalStep, request: ApprovalRequest, user: Any) -> bool:
    from apps.accounts.models import Membership
    from apps.employees.services import current_assignment
    from apps.permissions.models import RoleAssignment

    if user is None or (request.requested_by_id and user.pk == request.requested_by_id):
        return False  # nobody approves their own request
    if step.approver_type == ApprovalStep.ApproverType.USER:
        return step.user_id == user.pk
    if step.approver_type == ApprovalStep.ApproverType.ROLE:
        membership = Membership.objects.filter(user=user, company_id=request.company_id,
                                               is_active=True).first()
        if membership is None:
            return False
        if membership.is_owner and step.role and step.role.grants("*"):
            return True
        return RoleAssignment.objects.filter(membership=membership, role=step.role).exists()
    employee = request.requester_employee
    if employee is None:
        return False
    assignment = current_assignment(employee)
    if assignment is None:
        return False
    if step.approver_type == ApprovalStep.ApproverType.SUPERVISOR:
        return bool(assignment.supervisor and assignment.supervisor.user_id == user.pk)
    if step.approver_type == ApprovalStep.ApproverType.DEPARTMENT_HEAD:
        head = assignment.department.head if assignment.department else None
        return bool(head and head.user_id == user.pk)
    return False


def _finish(request: ApprovalRequest, status: str, *, actor: Any, action: str,
            note: str = "") -> None:
    ApprovalAction.objects.create(request=request, step_order=request.current_step,
                                  action=action, actor=actor, note=note)
    request.status = status
    request.current_step = None
    request.decided_at = timezone.now()
    request.save(update_fields=["status", "current_step", "decided_at", "updated_at"])
    transaction.on_commit(lambda: approval_decided.send(sender=ApprovalRequest,
                                                        request=request, status=status))


@transaction.atomic
def decide(request: ApprovalRequest, *, by: Any, approve: bool, note: str = "") -> ApprovalRequest:
    request = ApprovalRequest.objects.select_for_update().get(pk=request.pk)
    if request.status != ApprovalRequest.Status.PENDING:
        raise NotAllowed(f"This request is already {request.status}", code="invalid_transition")
    step = request.chain.steps.get(order=request.current_step) if request.chain else None
    if step is None or not eligible_approver(step, request, by):
        raise PermissionRequired("You are not an approver for this step",
                                 code="not_approver")
    if not approve:
        if not note.strip():
            raise InvalidInput("Give a reason when rejecting", code="reason_required")
        _finish(request, ApprovalRequest.Status.REJECTED, actor=by,
                action=ApprovalAction.Action.REJECT, note=note)
    else:
        remaining = [o for o in request.step_orders if o > step.order]
        if remaining:
            ApprovalAction.objects.create(request=request, step_order=step.order,
                                          action=ApprovalAction.Action.APPROVE, actor=by,
                                          note=note)
            request.current_step = remaining[0]
            request.save(update_fields=["current_step", "updated_at"])
        else:
            _finish(request, ApprovalRequest.Status.APPROVED, actor=by,
                    action=ApprovalAction.Action.APPROVE, note=note)
    log_action("approval.decided", actor=by, target=request,
               changes={"approve": approve, "step": step.order})
    return request


@transaction.atomic
def cancel(request: ApprovalRequest, *, by: Any, note: str = "") -> ApprovalRequest:
    request = ApprovalRequest.objects.select_for_update().get(pk=request.pk)
    if request.status != ApprovalRequest.Status.PENDING:
        raise NotAllowed(f"This request is already {request.status}", code="invalid_transition")
    if by is None or by.pk != request.requested_by_id:
        raise PermissionRequired("Only the requester can cancel", code="not_requester")
    _finish(request, ApprovalRequest.Status.CANCELLED, actor=by,
            action=ApprovalAction.Action.CANCEL, note=note)
    return request


def waiting_for(user: Any) -> list[ApprovalRequest]:
    """Pending requests this user can act on now."""
    pending = ApprovalRequest.objects.filter(status=ApprovalRequest.Status.PENDING,
                                             chain__isnull=False).select_related("chain")
    result = []
    for r in pending:
        step = r.chain.steps.filter(order=r.current_step).first()
        if step and eligible_approver(step, r, user):
            result.append(r)
    return result
