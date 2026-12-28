"""API blueprints。"""

from .agent_bridge import bp as agent_bridge_bp
from .appeal import bp as appeal_bp
from .attachments import bp as attachments_bp
from .bridge import bp as bridge_bp
from .clinic_assist import bp as clinic_assist_bp
from .clients import bp as clients_bp
from .cycle_chunks import bp as cycle_chunks_bp
from .cycles import bp as cycles_bp
from .emr_packaging import bp as emr_packaging_bp
from .his_integration import bp as his_bp
from .live_encounter import bp as live_encounter_bp
from .misc import bp as misc_bp
from .monthly import bp as monthly_bp
from .nhi_cloud import bp as nhi_cloud_bp
from .patient_archives import bp as patient_archives_bp
from .photo_intake import bp as photo_intake_bp
from .printing import bp as printing_bp
from .rules import bp as rules_bp
from .sampling import bp as sampling_bp
from .soap_recording import bp as soap_recording_bp
from .soap_review import bp as soap_review_bp
from .soap_review_queue import bp as soap_review_queue_bp
from .status import bp as status_bp
from .setup import bp as setup_bp
from .vault import bp as vault_bp

ALL_BLUEPRINTS = (
    misc_bp,
    sampling_bp,
    appeal_bp,
    attachments_bp,
    printing_bp,
    monthly_bp,
    rules_bp,
    his_bp,
    vault_bp,
    bridge_bp,
    clinic_assist_bp,
    emr_packaging_bp,
    soap_review_bp,
    agent_bridge_bp,
    soap_recording_bp,
    soap_review_queue_bp,
    cycles_bp,
    cycle_chunks_bp,
    clients_bp,
    status_bp,
    setup_bp,
    live_encounter_bp,
    nhi_cloud_bp,
    patient_archives_bp,
    photo_intake_bp,
)
