ALTER TABLE profiles ADD COLUMN preferred_unit TEXT CHECK (preferred_unit IN ('lb','kg'));
