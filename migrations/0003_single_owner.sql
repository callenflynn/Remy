-- Exactly one Person may hold rank 0 (the configured owner).
CREATE UNIQUE INDEX uq_people_single_owner ON people (trust_rank) WHERE trust_rank = 0;
