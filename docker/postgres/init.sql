-- The application role: owns its tables but is NOT a superuser, so row-level security applies.
CREATE ROLE worknexa LOGIN PASSWORD 'worknexa' CREATEDB;
CREATE DATABASE worknexa OWNER worknexa;
