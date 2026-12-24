from django.db.models.signals import post_migrate, post_save
from django.dispatch import receiver


@receiver(post_migrate)
def setup_roles(sender, **kwargs):
    pass


@receiver(post_save, sender='core.Notification')
def notification_creee(sender, instance, created, **kwargs):
    """Dès qu'une notification est enregistrée, l'envoie aux appareils abonnés."""
    if not created:
        return
    from .push import envoyer_notification

    envoyer_notification(instance)
