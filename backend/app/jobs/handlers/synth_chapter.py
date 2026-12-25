"""``synth_chapter`` (dispatcher role): render a chapter's missing segments on the TTS endpoint.

Payload ``{"render_id", "chapter_id"}``. The work is in :mod:`app.dispatch.dispatcher`; the
endpoint client comes from :func:`app.dispatch.dispatcher.get_endpoint_client` (tests replace
it with ``override_endpoint_client``).
"""

from app.dispatch import dispatcher
from app.jobs.registry import JobContext, register
from app.models import JobKind


@register(JobKind.SYNTH_CHAPTER)
async def synth_chapter(ctx: JobContext) -> None:
    await dispatcher.synth_chapter(ctx, dispatcher.get_endpoint_client(ctx.settings))
