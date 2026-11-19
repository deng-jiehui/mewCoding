from pipeline import checkpoint, identity, sink


def run(events, directory, batch_size=2, stop=None, stop_id=None):
    if type(batch_size) is not int or batch_size < 1:
        raise ValueError("batch_size 必须为正整数")
    offset = checkpoint.read(directory)
    for start in range(offset, len(events), batch_size):
        for position, event in enumerate(events[start:start + batch_size]):
            index = start + position
            checkpoint.save(directory, index + 1)
            if stop == "before_accept" and event["id"] == stop_id:
                raise RuntimeError("INJECTED_BEFORE_ACCEPT")
            sink.accept(directory, identity.key(event, position), event)
            if stop == "after_accept" and event["id"] == stop_id:
                raise RuntimeError("INJECTED_AFTER_ACCEPT")
