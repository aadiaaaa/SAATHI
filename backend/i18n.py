"""Multilingual templates, BCP-47 mappings, and localized date/number readback."""

from datetime import datetime

LANGUAGE_CODES: dict[str, str] = {
    "English": "en-IN",
    "Hindi": "hi-IN",
    "Kannada": "kn-IN",
    "Telugu": "te-IN",
}

_CODE_TO_LANGUAGE: dict[str, str] = {
    "en": "English",
    "en-in": "English",
    "english": "English",
    "hi": "Hindi",
    "hi-in": "Hindi",
    "hindi": "Hindi",
    "kn": "Kannada",
    "kn-in": "Kannada",
    "kannada": "Kannada",
    "te": "Telugu",
    "te-in": "Telugu",
    "telugu": "Telugu",
}

_MONTHS: dict[str, tuple[str, ...]] = {
    "English": (
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ),
    "Hindi": (
        "जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून",
        "जुलाई", "अगस्त", "सितम्बर", "अक्टूबर", "नवम्बर", "दिसम्बर",
    ),
    "Kannada": (
        "ಜನವರಿ", "ಫೆಬ್ರವರಿ", "ಮಾರ್ಚ್", "ಏಪ್ರಿಲ್", "ಮೇ", "ಜೂನ್",
        "ಜುಲೈ", "ಆಗಸ್ಟ್", "ಸೆಪ್ಟೆಂಬರ್", "ಅಕ್ಟೋಬರ್", "ನವೆಂಬರ್", "ಡಿಸೆಂಬರ್",
    ),
    "Telugu": (
        "జనవరి", "ఫిబ్రవరి", "మార్చి", "ఏప్రిల్", "మే", "జూన్",
        "జులై", "ఆగస్టు", "సెప్టెంబర్", "అక్టోబర్", "నవంబర్", "డిసెంబర్",
    ),
}


def normalize_language(language: str | None) -> str:
    """Resolve a language name or BCP-47 code to one of English/Hindi/Kannada/Telugu."""
    key = (language or "").strip().lower()
    return _CODE_TO_LANGUAGE.get(key, "English")


def get_language_code(language: str | None) -> str:
    """Return the BCP-47 language code (en-IN, hi-IN, kn-IN, te-IN)."""
    return LANGUAGE_CODES[normalize_language(language)]


def format_datetime_readback(slot_iso: str, language: str = "English") -> str:
    """Format an ISO slot timestamp into natural readback text in the target language."""
    lang = normalize_language(language)
    try:
        dt = datetime.fromisoformat(slot_iso)
    except ValueError:
        return slot_iso
    month_name = _MONTHS[lang][dt.month - 1]
    hour_12 = dt.hour % 12 or 12
    minute_str = f"{dt.minute:02d}"

    if lang == "Hindi":
        period = "सुबह" if dt.hour < 12 else ("दोपहर" if dt.hour < 17 else "शाम")
        return f"{dt.day} {month_name} {dt.year} को {period} {hour_12}:{minute_str} बजे"
    if lang == "Kannada":
        period = "ಬೆಳಗ್ಗೆ" if dt.hour < 12 else ("ಮಧ್ಯಾಹ್ನ" if dt.hour < 17 else "ಸಂಜೆ")
        return f"{dt.day} {month_name} {dt.year} ರಂದು {period} {hour_12}:{minute_str} ಗಂಟೆಗೆ"
    if lang == "Telugu":
        period = "ఉదయం" if dt.hour < 12 else ("మధ్యాహ్నం" if dt.hour < 17 else "సాయంత్రం")
        return f"{dt.day} {month_name} {dt.year} న {period} {hour_12}:{minute_str} గంటలకు"
    ampm = "AM" if dt.hour < 12 else "PM"
    return f"{dt.day} {month_name} {dt.year} at {hour_12}:{minute_str} {ampm}"


def format_arrival_note(leave_home: dict | None, language: str = "English") -> str:
    """Format leave-home departure guidance in the target language."""
    if not leave_home:
        return ""
    lang = normalize_language(language)
    leave_by = leave_home.get("leave_home_by") or ""
    if not leave_by or leave_by == "Check slot time":
        return ""
    time_part = leave_by.split(" ")[-1]
    if lang == "Hindi":
        return f" कृपया {time_part} बजे तक घर से निकलें।"
    if lang == "Kannada":
        return f" ದಯವಿಟ್ಟು {time_part} ರೊಳಗೆ ಮನೆಯಿಂದ ಹೊರಡಿ."
    if lang == "Telugu":
        return f" దయచేసి {time_part} లోపు ఇంటి నుండి బయలుదేరండి."
    return f" {leave_home.get('arrival_window', '')}."


TEMPLATES: dict[str, dict[str, str]] = {
    "English": {
        "urgent_handoff": (
            "This sounds urgent. I am alerting hospital staff for immediate human assistance right now. "
            "Please stay where you are or alert the nearest care desk if this is a medical emergency."
        ),
        "unknown_fallback": (
            "This information is not in the approved hospital guide. "
            "Would you like me to connect you with hospital staff?"
        ),
        "greeting": (
            "Hello! I am SAATHI. I can check doctor slots, verify or register your profile, "
            "book or reschedule appointments, share general hospital information, or connect you with staff."
        ),
        "booking_confirmed": (
            "Confirmed your {department} appointment with {doctor} for {slot_readback} "
            "(Booking ID: {appointment_id}).{arrival_note}"
        ),
        "booking_failed": (
            "I am sorry, I could not book that slot ({error}). "
            "Would you like me to connect you with hospital staff?"
        ),
        "reschedule_confirmed": (
            "Rescheduled successfully with {doctor} for {slot_readback} "
            "(New Booking ID: {appointment_id})."
        ),
        "reschedule_failed": (
            "I am sorry, rescheduling failed ({error}). Your original appointment is unchanged. "
            "Would you like me to connect you with hospital staff?"
        ),
        "verify_success": "Verified {name} (Patient ID: {patient_id}). How can I assist you today?",
        "verify_failed": "Verification failed. Please check your phone number and date of birth.",
        "register_success": "Registered and verified {name} (Patient ID: {patient_id}).",
        "register_failed": (
            "I am sorry, registration failed ({error}). Would you like me to connect you with staff?"
        ),
        "slots_available": (
            "{doctor} ({department}) has {count} available slots. Next slots: {preview}."
        ),
        "slots_none": (
            "There are currently no open slots for {doctor} ({department}). "
            "Would you like me to connect you with hospital staff?"
        ),
        "medical_refusal": (
            "I cannot provide medical diagnosis, treatment, or medication advice. "
            "Would you like me to connect you with hospital staff?"
        ),
        "error_handoff": (
            "I am sorry, I could not complete that request automatically. "
            "I can connect you with hospital staff for assistance."
        ),
        "handoff_ok": (
            "I have routed your request to hospital staff ({task_id}). A staff member will assist you shortly."
        ),
        "need_verify": "To verify your profile, please share your registered phone number and date of birth (YYYY-MM-DD).",
        "need_book_details": (
            "Please share your verified patient details (or verify with phone and date of birth) "
            "and which department or doctor you would like to see."
        ),
        "ai_offline_handoff": "AI assistant is offline, connecting you to staff.",
        "turn_hold_wait": "Take your time.",
        "turn_hold_handoff_offer": (
            "I have not heard from you for 20 seconds. Would you like me to connect you with hospital staff?"
        ),
    },
    "Hindi": {
        "urgent_handoff": (
            "यह गंभीर स्थिति लग रही है। मैं अभी तुरंत अस्पताल स्टाफ को सहायता के लिए सूचित कर रहा हूँ। "
            "कृपया नजदीकी केयर डेस्क या आपातकालीन सहायता से संपर्क करें।"
        ),
        "unknown_fallback": (
            "यह जानकारी स्वीकृत अस्पताल गाइड में उपलब्ध नहीं है। "
            "क्या मैं आपका प्रश्न अस्पताल स्टाफ को भेज दूँ?"
        ),
        "greeting": (
            "नमस्ते! मैं साथी हूँ। मैं डॉक्टर के स्लॉट देख सकता हूँ, आपका प्रोफ़ाइल सत्यापित या पंजीकृत कर सकता हूँ, "
            "अपॉइंटमेंट बुक या रीशेड्यूल कर सकता हूँ, और आपको अस्पताल स्टाफ से जोड़ सकता हूँ।"
        ),
        "booking_confirmed": (
            "{doctor} ({department}) के साथ आपका अपॉइंटमेंट {slot_readback} के लिए कन्फर्म हो गया है "
            "(बुकिंग आईडी: {appointment_id})।{arrival_note}"
        ),
        "booking_failed": (
            "क्षमा करें, मैं यह स्लॉट बुक नहीं कर सका ({error})। "
            "क्या मैं आपको अस्पताल स्टाफ से जोड़ दूँ?"
        ),
        "reschedule_confirmed": (
            "{doctor} के साथ आपका अपॉइंटमेंट {slot_readback} के लिए सफलतापूर्वक रीशेड्यूल हो गया है "
            "(नई बुकिंग आईडी: {appointment_id})।"
        ),
        "reschedule_failed": (
            "क्षमा करें, रीशेड्यूल सफल नहीं हो सका ({error})। आपका मूल अपॉइंटमेंट सुरक्षित है। "
            "क्या मैं आपको अस्पताल स्टाफ से जोड़ दूँ?"
        ),
        "verify_success": "{name} का सत्यापन हो गया है (रोगी आईडी: {patient_id})। मैं आपकी क्या सहायता कर सकता हूँ?",
        "verify_failed": "सत्यापन असफल रहा। कृपया अपना फ़ोन नंबर और जन्म तिथि जांचें।",
        "register_success": "{name} का पंजीकरण और सत्यापन पूरा हो गया है (रोगी आईडी: {patient_id})।",
        "register_failed": (
            "क्षमा करें, पंजीकरण पूरा नहीं हो सका ({error})। क्या मैं आपको अस्पताल स्टाफ से जोड़ दूँ?"
        ),
        "slots_available": (
            "{doctor} ({department}) के लिए कुल {count} स्लॉट उपलब्ध हैं। अगले स्लॉट: {preview}।"
        ),
        "slots_none": (
            "फ़िलहाल {doctor} ({department}) के लिए कोई स्लॉट उपलब्ध नहीं है। "
            "क्या मैं आपको अस्पताल स्टाफ से जोड़ दूँ?"
        ),
        "medical_refusal": (
            "मैं चिकित्सकीय निदान, उपचार या दवा की सलाह नहीं दे सकता। "
            "क्या मैं आपको अस्पताल स्टाफ से जोड़ दूँ?"
        ),
        "error_handoff": (
            "क्षमा करें, मैं यह अनुरोध स्वतः पूरा नहीं कर सका। सहायता के लिए मैं आपको अस्पताल स्टाफ से जोड़ सकता हूँ।"
        ),
        "handoff_ok": (
            "मैंने आपका अनुरोध अस्पताल स्टाफ ({task_id}) को भेज दिया है। स्टाफ शीघ्र ही आपकी सहायता करेगा।"
        ),
        "need_verify": "सत्यापन के लिए कृपया अपना पंजीकृत फ़ोन नंबर और जन्म तिथि (YYYY-MM-DD) बताएं।",
        "need_book_details": "कृपया सत्यापन के लिए फ़ोन नंबर व जन्म तिथि और पसंदीदा विभाग या डॉक्टर बताएं।",
        "ai_offline_handoff": "AI सहायक अभी ऑफ़लाइन है, आपको अस्पताल स्टाफ़ से जोड़ा जा रहा है।",
        "turn_hold_wait": "अपना समय लें, कोई जल्दी नहीं है।",
        "turn_hold_handoff_offer": (
            "20 सेकंड से आपकी आवाज़ नहीं आई है। क्या मैं आपको सहायता के लिए अस्पताल स्टाफ़ से जोड़ दूँ?"
        ),
    },
    "Kannada": {
        "urgent_handoff": (
            "ಇದು ತುರ್ತು ಪರಿಸ್ಥಿತಿಯಂತೆ ತೋರುತ್ತಿದೆ. ತಕ್ಷಣವೇ ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಗೆ ಮಾಹಿತಿ ನೀಡಲಾಗುತ್ತಿದೆ. "
            "ದಯವಿಟ್ಟು ಹತ್ತಿರದ ಕೇರ್ ಡೆಸ್ಕ್ ಅಥವಾ ತುರ್ತು ಸೇವೆಯನ್ನು ಸಂಪರ್ಕಿಸಿ."
        ),
        "unknown_fallback": (
            "ಈ ಮಾಹಿತಿ ಅನುಮೋದಿತ ಆಸ್ಪತ್ರೆ ಮಾರ್ಗದರ್ಶಿಯಲ್ಲಿ ಲಭ್ಯವಿಲ್ಲ. "
            "ನಿಮ್ಮ ಪ್ರಶ್ನೆಯನ್ನು ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಗೆ ಕಳುಹಿಸಲೇ?"
        ),
        "greeting": (
            "ನಮಸ್ಕಾರ! ನಾನು ಸಾಥಿ. ನಾನು ವೈದ್ಯರ ಸ್ಲಾಟ್‌ಗಳನ್ನು ಪರಿಶೀಲಿಸಬಹುದು, ನಿಮ್ಮ ಪ್ರೊಫೈಲ್ ಅನ್ನು ನೋಂದಾಯಿಸಬಹುದು ಅಥವಾ ಪರಿಶೀಲಿಸಬಹುದು, "
            "ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಬುಕ್ ಅಥವಾ ಮರುಹೊಂದಿಸಬಹುದು, ಹಾಗೂ ಸಿಬ್ಬಂದಿಗೆ ಸಂಪರ್ಕಿಸಬಹುದು."
        ),
        "booking_confirmed": (
            "{doctor} ({department}) ಅವರೊಂದಿಗೆ ನಿಮ್ಮ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ {slot_readback} ಕ್ಕೆ ದೃಢಪಟ್ಟಿದೆ "
            "(ಬುಕಿಂಗ್ ಐಡಿ: {appointment_id}).{arrival_note}"
        ),
        "booking_failed": (
            "ಕ್ಷಮಿಸಿ, ಆ ಸ್ಲಾಟ್ ಬುಕ್ ಮಾಡಲು ಸಾಧ್ಯವಾಗಲಿಲ್ಲ ({error}). "
            "ನಾನು ನಿಮ್ಮನ್ನು ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಗೆ ಸಂಪರ್ಕಿಸಲೇ?"
        ),
        "reschedule_confirmed": (
            "{doctor} ಅವರೊಂದಿಗೆ ನಿಮ್ಮ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ {slot_readback} ಕ್ಕೆ ಯಶಸ್ವಿಯಾಗಿ ಮರುಹೊಂದಿಸಲಾಗಿದೆ "
            "(ಹೊಸ ಬುಕಿಂಗ್ ಐಡಿ: {appointment_id})."
        ),
        "reschedule_failed": (
            "ಕ್ಷಮಿಸಿ, ಮರುಹೊಂದಿಸಲು ಸಾಧ್ಯವಾಗಲಿಲ್ಲ ({error}). ನಿಮ್ಮ ಮೂಲ ಅಪಾಯಿಂಟ್‌ಮೆಂಟ್ ಹಾಗೆಯೇ ಇದೆ. "
            "ನಾನು ನಿಮ್ಮನ್ನು ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಗೆ ಸಂಪರ್ಕಿಸಲೇ?"
        ),
        "verify_success": "{name} ಅವರನ್ನು ಪರಿಶೀಲಿಸಲಾಗಿದೆ (ರೋಗಿ ಐಡಿ: {patient_id}). ನಾನು ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?",
        "verify_failed": "ಪರಿಶೀಲನೆ ವಿಫಲವಾಗಿದೆ. ದಯವಿಟ್ಟು ನಿಮ್ಮ ಫೋನ್ ಸಂಖ್ಯೆ ಮತ್ತು ಜನ್ಮ ದಿನಾಂಕವನ್ನು ಪರಿಶೀಲಿಸಿ.",
        "register_success": "{name} ಅವರನ್ನು ನೋಂದಾಯಿಸಿ ಪರಿಶೀಲಿಸಲಾಗಿದೆ (ರೋಗಿ ಐಡಿ: {patient_id}).",
        "register_failed": (
            "ಕ್ಷಮಿಸಿ, ನೋಂದಣಿ ವಿಫಲವಾಗಿದೆ ({error}). ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಗೆ ಸಂಪರ್ಕಿಸಲೇ?"
        ),
        "slots_available": (
            "{doctor} ({department}) ಅವರಿಗೆ ಒಟ್ಟು {count} ಸ್ಲಾಟ್‌ಗಳು ಲಭ್ಯವಿವೆ. ಮುಂದಿನ ಸ್ಲಾಟ್‌ಗಳು: {preview}."
        ),
        "slots_none": (
            "ಪ್ರಸ್ತುತ {doctor} ({department}) ಅವರಿಗೆ ಯಾವುದೇ ಖಾಲಿ ಸ್ಲಾಟ್‌ಗಳಿಲ್ಲ. "
            "ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಗೆ ಸಂಪರ್ಕಿಸಲೇ?"
        ),
        "medical_refusal": (
            "ನಾನು ವೈದ್ಯಕೀಯ ರೋಗನಿರ್ಣಯ, ಚಿಕಿತ್ಸೆ ಅಥವಾ ಔಷಧ ಸಲಹೆ ನೀಡಲು ಸಾಧ್ಯವಿಲ್ಲ. "
            "ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಗೆ ಸಂಪರ್ಕಿಸಲೇ?"
        ),
        "error_handoff": (
            "ಕ್ಷಮಿಸಿ, ಆ ವಿನಂತಿಯನ್ನು ಸ್ವಯಂಚಾಲಿತವಾಗಿ ಪೂರ್ಣಗೊಳಿಸಲು ಸಾಧ್ಯವಾಗಲಿಲ್ಲ. ಸಹಾಯಕ್ಕಾಗಿ ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಯನ್ನು ಸಂಪರ್ಕಿಸಬಹುದು."
        ),
        "handoff_ok": (
            "ನಿಮ್ಮ ವಿನಂತಿಯನ್ನು ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಗೆ ({task_id}) ಕಳುಹಿಸಲಾಗಿದೆ. ಸಿಬ್ಬಂದಿ ಶೀಘ್ರದಲ್ಲೇ ಸಹಾಯ ಮಾಡುತ್ತಾರೆ."
        ),
        "need_verify": "ಪರಿಶೀಲನೆಗಾಗಿ ದಯವಿಟ್ಟು ನಿಮ್ಮ ಫೋನ್ ಸಂಖ್ಯೆ ಮತ್ತು ಜನ್ಮ ದಿನಾಂಕ (YYYY-MM-DD) ನೀಡಿ.",
        "need_book_details": "ದಯವಿಟ್ಟು ಪರಿಶೀಲನೆಗಾಗಿ ಫೋನ್ ಸಂಖ್ಯೆ ಮತ್ತು ಜನ್ಮ ದಿನಾಂಕ ಹಾಗೂ ಬೇಕಾದ ವಿಭಾಗ ಅಥವಾ ವೈದ್ಯರನ್ನು ತಿಳಿಸಿ.",
        "ai_offline_handoff": "AI ಸಹಾಯಕರು ಈಗ ಆಫ್‌ಲೈನ್‌ನಲ್ಲಿದ್ದಾರೆ, ನಿಮ್ಮನ್ನು ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಗೆ ಸಂಪರ್ಕಿಸಲಾಗುತ್ತಿದೆ.",
        "turn_hold_wait": "ನಿಮ್ಮ ಸಮಯ ತೆಗೆದುಕೊಳ್ಳಿ.",
        "turn_hold_handoff_offer": (
            "ಕಳೆದ 20 ಸೆಕೆಂಡುಗಳಿಂದ ನಿಮ್ಮ ಮಾತು ಕೇಳಿಸಲಿಲ್ಲ. ಸಹಾಯಕ್ಕಾಗಿ ಆಸ್ಪತ್ರೆ ಸಿಬ್ಬಂದಿಗೆ ಸಂಪರ್ಕಿಸಲೇ?"
        ),
    },
    "Telugu": {
        "urgent_handoff": (
            "ఇది అత్యవసర పరిస్థితిలా ఉంది. వెంటనే ఆసుపత్రి సిబ్బందికి సహాయం కోసం సమాచారం పంపుతున్నాను. "
            "దయచేసి సమీపంలోని కేర్ డెస్క్ లేదా అత్యవసర సహాయాన్ని సంప్రదించండి."
        ),
        "unknown_fallback": (
            "ఈ సమాచారం ఆమోదించబడిన ఆసుపత్రి గైడ్‌లో లేదు. "
            "సహాయం కోసం మిమ్మల్ని ఆసుపత్రి సిబ్బందితో కలపమంటారా?"
        ),
        "greeting": (
            "నమస్కారం! నేను సాథీని. నేను డాక్టర్ స్లాట్‌లను తనిఖీ చేయగలను, మీ ప్రొఫైల్‌ను నమోదు లేదా ధృవీకరించగలను, "
            "అపాయింట్‌మెంట్ బుక్ లేదా రీషెడ్యూల్ చేయగలను, మరియు ఆసుపత్రి సిబ్బందితో కలపగలను."
        ),
        "booking_confirmed": (
            "{doctor} ({department}) తో మీ అపాయింట్‌మెంట్ {slot_readback} కు నిర్ధారించబడింది "
            "(బుకింగ్ ఐడి: {appointment_id}).{arrival_note}"
        ),
        "booking_failed": (
            "క్షమించండి, ఆ స్లాట్‌ను బుక్ చేయలేకపోయాను ({error}). "
            "మిమ్మల్ని ఆసుపత్రి సిబ్బందితో కలపమంటారా?"
        ),
        "reschedule_confirmed": (
            "{doctor} తో మీ అపాయింట్‌మెంట్ {slot_readback} కు విజయవంతంగా రీషెడ్యూల్ చేయబడింది "
            "(కొత్త బుకింగ్ ఐడి: {appointment_id})."
        ),
        "reschedule_failed": (
            "క్షమించండి, రీషెడ్యూల్ చేయలేకపోయాను ({error}). మీ అసలు అపాయింట్‌మెంట్ అలాగే ఉంది. "
            "మిమ్మల్ని ఆసుపత్రి సిబ్బందితో కలపమంటారా?"
        ),
        "verify_success": "{name} గారి ప్రొఫైల్ ధృవీకరించబడింది (రోగి ఐడి: {patient_id}). నేను మీకు ఎలా సహాయపడగలను?",
        "verify_failed": "ధృవీకరణ విఫలమైంది. దయచేసి మీ ఫోన్ నంబర్ మరియు పుట్టిన తేదీని తనిఖీ చేయండి.",
        "register_success": "{name} గారి నమోదు మరియు ధృవీకరణ పూర్తయింది (రోగి ఐడి: {patient_id}).",
        "register_failed": (
            "క్షమించండి, నమోదు విఫలమైంది ({error}). ఆసుపత్రి సిబ్బందితో కలపమంటారా?"
        ),
        "slots_available": (
            "{doctor} ({department}) వద్ద మొత్తం {count} స్లాట్లు అందుబాటులో ఉన్నాయి. తదుపరి స్లాట్లు: {preview}."
        ),
        "slots_none": (
            "ప్రస్తుతం {doctor} ({department}) వద్ద ఖాళీ స్లాట్లు లేవు. "
            "ఆసుపత్రి సిబ్బందితో కలపమంటారా?"
        ),
        "medical_refusal": (
            "నేను వైద్య నిర్ధారణ, చికిత్స లేదా మందుల సలహా ఇవ్వలేను. "
            "మిమ్మల్ని ఆసుపత్రి సిబ్బందితో కలపమంటారా?"
        ),
        "error_handoff": (
            "క్షమించండి, ఆ అభ్యర్థనను స్వయంచాలకంగా పూర్తి చేయలేకపోయాను. సహాయం కోసం ఆసుపత్రి సిబ్బందిని సంప్రదించవచ్చు."
        ),
        "handoff_ok": (
            "మీ అభ్యర్థనను ఆసుపత్రి సిబ్బందికి ({task_id}) పంపాను. సిబ్బంది త్వరలో సహాయం చేస్తారు."
        ),
        "need_verify": "ధృవీకరణ కోసం దయచేసి మీ ఫోన్ నంబర్ మరియు పుట్టిన తేదీ (YYYY-MM-DD) చెప్పండి.",
        "need_book_details": "దయచేసి ధృవీకరణ కోసం ఫోన్ నంబర్, పుట్టిన తేదీ మరియు కావలసిన విభాగం లేదా డాక్టర్ పేరు చెప్పండి.",
        "ai_offline_handoff": "AI సహాయకుడు ప్రస్తుతం ఆఫ్‌లైన్‌లో ఉన్నారు, మిమ్మల్ని ఆసుపత్రి సిబ్బందికి కనెక్ట్ చేస్తున్నాము.",
        "turn_hold_wait": "మీ సమయం తీసుకోండి.",
        "turn_hold_handoff_offer": (
            "గత 20 సెకన్లుగా మీ మాట వినిపించలేదు. సహాయం కోసం ఆసుపత్రి సిబ్బందికి మిమ్మల్ని కనెక్ట్ చేయమంటారా?"
        ),
    },
}


def get_template(language: str | None, key: str, **kwargs) -> str:
    """Format a localized template string in the normalized target language."""
    lang = normalize_language(language)
    pack = TEMPLATES.get(lang, TEMPLATES["English"])
    raw = pack.get(key, TEMPLATES["English"][key])
    return raw.format(**kwargs) if kwargs else raw
