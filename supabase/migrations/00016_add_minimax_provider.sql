-- Extend provider_t enum with MiniMax in its own transaction
-- (PostgreSQL forbids referencing a newly added enum value in the same transaction)
ALTER TYPE provider_t ADD VALUE IF NOT EXISTS 'minimax';
