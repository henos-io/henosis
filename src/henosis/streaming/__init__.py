"""Streaming observations: live sources (MQTT, replay) feeding a rolling in-memory buffer.

An observation bound with `topic_template` reads from this buffer instead of a
store. henosis still stores nothing durable: the buffer holds the last
`retain_hours` of readings per topic and is lost on restart; history beyond it
belongs in a historian bound to its own property.
"""

from henosis.streaming.hub import Message, StreamHub, hub_for, topic_pattern

__all__ = ["Message", "StreamHub", "hub_for", "topic_pattern"]
