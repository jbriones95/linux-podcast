def rate_requires_seek(rate):
    """Whether a playback rate needs GStreamer's seek-based rate change."""
    return abs(float(rate) - 1.0) >= 0.001


def next_after_finish(queue_ids, finished_id):
    """Id to play after ``finished_id`` ends, captured before it is removed.

    Returns the item following ``finished_id`` in ``queue_ids``, the first
    item when ``finished_id`` is not in the queue, or ``None`` when the queue
    is empty or ``finished_id`` is the last item.
    """
    ids = list(queue_ids or ())
    if not ids:
        return None
    try:
        index = ids.index(finished_id)
    except ValueError:
        return ids[0]
    if index + 1 < len(ids):
        return ids[index + 1]
    return None
