from enrollments.models import Notice


def unread_notices(request):
    if not request.user.is_authenticated:
        return {"unread_notices_count": 0}
    return {
        "unread_notices_count": Notice.objects.filter(
            student=request.user, is_read=False
        ).count()
    }
