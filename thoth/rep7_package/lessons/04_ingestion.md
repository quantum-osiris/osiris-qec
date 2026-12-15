# Lesson 04 — Hardware ingestion
Map registers by NAME (syn_r0/data/echo), never by position; preserve provider shot order exactly;
reject malformed records with explicit reasons (wrong bit width, missing register, shot-count
mismatch, non-binary payload). See osiris_qec/hardware_ingestion.py and tests/test_hardware_ingestion.py.
