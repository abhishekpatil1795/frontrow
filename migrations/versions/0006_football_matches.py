"""Add sports catalog metadata and stadium inventory."""

from alembic import op

revision = "0006_football_matches"
down_revision = "0005_booking_operations"


def upgrade():
    op.execute("""
        ALTER TABLE show_titles ADD COLUMN category text NOT NULL DEFAULT 'CINEMA'
        CHECK (category IN ('CINEMA','SPORTS','CONCERT'))
    """)
    op.execute("""
        ALTER TABLE venues ADD COLUMN venue_type text NOT NULL DEFAULT 'CINEMA'
        CHECK (venue_type IN ('CINEMA','STADIUM'))
    """)
    op.execute("""
        INSERT INTO layouts (id,label,row_count,column_count)
        VALUES ('stadium','Stadium bowl',8,12) ON CONFLICT (id) DO NOTHING
    """)
    op.execute("""
        INSERT INTO venues (id,city,name,district,layout_id,venue_type) VALUES
          ('mumbai-wankhede','Mumbai','Wankhede Stadium','Marine Drive','stadium','STADIUM'),
          ('delhi-jawaharlal','New Delhi','Jawaharlal Nehru Stadium','Lodhi Road','stadium','STADIUM'),
          ('bengaluru-kanteerava','Bengaluru','Sree Kanteerava Stadium','Cubbon Road','stadium','STADIUM')
        ON CONFLICT (id) DO UPDATE SET layout_id='stadium', venue_type='STADIUM'
    """)


def downgrade():
    op.execute("DELETE FROM venues WHERE id IN ('mumbai-wankhede','delhi-jawaharlal','bengaluru-kanteerava')")
    op.execute("DELETE FROM layouts WHERE id='stadium'")
    op.execute("ALTER TABLE venues DROP COLUMN venue_type")
    op.execute("ALTER TABLE show_titles DROP COLUMN category")
