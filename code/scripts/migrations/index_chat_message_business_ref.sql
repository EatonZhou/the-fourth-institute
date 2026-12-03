-- Run outside a transaction so message writers remain available during the build.
CREATE INDEX CONCURRENTLY IF NOT EXISTS chat_message_positions_business_ref_idx
    ON agent.chat_message_positions(business_ref) WHERE business_ref IS NOT NULL;
