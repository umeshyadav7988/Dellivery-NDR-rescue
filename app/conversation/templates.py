"""Every customer-facing sentence, in English, Hindi, Hinglish and Tamil.

Replies are templates on purpose: the brand-safety rules (no refunds, discounts or free
delivery; no arguing; one reminder) are guaranteed by construction instead of by
prompting, and Legal/brands can review the exact wording. The LLM is only used to
*understand* customers, never to write to them.
"""
from __future__ import annotations

from datetime import date

from app.conversation import dates

T: dict[str, dict[str, str]] = {
    # ------------------------------------------------------------------ greetings
    "greet_friendly": {
        "en": "Hi {name}!", "hi": "नमस्ते {name} जी!", "hinglish": "Namaste {name} ji!", "ta": "வணக்கம் {name}!",
    },
    "greet_formal": {
        "en": "Dear {name},", "hi": "नमस्कार {name} जी,", "hinglish": "Namaskar {name} ji,", "ta": "வணக்கம் {name} அவர்களே,",
    },
    # ------------------------------------------------------------------ openers
    "open_CUSTOMER_NOT_REACHABLE": {
        "en": "{greet} I'm the delivery assistant for your {brand} order (AWB {awb}, cash on delivery ₹{amount}). Our courier couldn't reach you on the last delivery attempt. Do you still want this order? Tell me a day (today up to 3 days ahead, no Sundays) and a time: morning, afternoon or evening.",
        "hi": "{greet} मैं आपके {brand} ऑर्डर (AWB {awb}, कैश ऑन डिलीवरी ₹{amount}) का डिलीवरी सहायक हूँ। पिछली डिलीवरी के समय हमारे कूरियर आपसे संपर्क नहीं कर पाए। क्या आपको यह ऑर्डर अभी भी चाहिए? कृपया दिन (आज से 3 दिन के अंदर, रविवार नहीं) और समय बताइए: सुबह, दोपहर या शाम।",
        "hinglish": "{greet} Main aapke {brand} order (AWB {awb}, cash on delivery ₹{amount}) ka delivery assistant hoon. Pichhli delivery ke time courier aapse contact nahi kar paaya. Kya aapko yeh order abhi bhi chahiye? Din batayein (aaj se 3 din ke andar, Sunday nahi) aur time: subah, dopahar ya shaam.",
        "ta": "{greet} உங்கள் {brand} ஆர்டருக்கான (AWB {awb}, கேஷ் ஆன் டெலிவரி ₹{amount}) டெலிவரி உதவியாளர் நான். கடந்த டெலிவரி முயற்சியில் எங்கள் கூரியர் உங்களைத் தொடர்பு கொள்ள முடியவில்லை. இந்த ஆர்டர் உங்களுக்கு இன்னும் வேண்டுமா? ஒரு நாளையும் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) நேரத்தையும் சொல்லுங்கள்: காலை, மதியம் அல்லது மாலை.",
    },
    "open_FUTURE_DELIVERY_REQUESTED": {
        "en": "{greet} I'm the delivery assistant for your {brand} order (AWB {awb}). Our courier noted that you asked for the delivery later. When would suit you? Tell me a day (today up to 3 days ahead, no Sundays) and a time: morning, afternoon or evening.",
        "hi": "{greet} मैं आपके {brand} ऑर्डर (AWB {awb}) का डिलीवरी सहायक हूँ। आपने डिलीवरी बाद में करने को कहा था। आपके लिए कौन सा समय ठीक रहेगा? कृपया दिन (आज से 3 दिन के अंदर, रविवार नहीं) और समय बताइए: सुबह, दोपहर या शाम।",
        "hinglish": "{greet} Main aapke {brand} order (AWB {awb}) ka delivery assistant hoon. Aapne delivery baad mein karne ko kaha tha. Aapke liye kab theek rahega? Din batayein (aaj se 3 din ke andar, Sunday nahi) aur time: subah, dopahar ya shaam.",
        "ta": "{greet} உங்கள் {brand} ஆர்டருக்கான (AWB {awb}) டெலிவரி உதவியாளர் நான். டெலிவரியை பின்னர் செய்யுமாறு நீங்கள் கேட்டிருந்தீர்கள். உங்களுக்கு எப்போது வசதி? ஒரு நாளையும் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) நேரத்தையும் சொல்லுங்கள்: காலை, மதியம் அல்லது மாலை.",
    },
    "open_ADDRESS_ISSUE": {
        "en": "{greet} I'm the delivery assistant for your {brand} order (AWB {awb}). Our courier couldn't find your address. Please send your full address with the house/flat number, a nearby landmark and the 6-digit pincode.",
        "hi": "{greet} मैं आपके {brand} ऑर्डर (AWB {awb}) का डिलीवरी सहायक हूँ। हमारे कूरियर को आपका पता नहीं मिल पाया। कृपया मकान/फ्लैट नंबर, पास का कोई लैंडमार्क और 6 अंकों के पिनकोड के साथ पूरा पता भेजिए।",
        "hinglish": "{greet} Main aapke {brand} order (AWB {awb}) ka delivery assistant hoon. Courier ko aapka address nahi mil paaya. Please poora address bhejiye: ghar/flat number, paas ka koi landmark aur 6 digit ka pincode.",
        "ta": "{greet} உங்கள் {brand} ஆர்டருக்கான (AWB {awb}) டெலிவரி உதவியாளர் நான். எங்கள் கூரியரால் உங்கள் முகவரியைக் கண்டுபிடிக்க முடியவில்லை. வீடு/பிளாட் எண், அருகிலுள்ள அடையாளம் (landmark) மற்றும் 6 இலக்க பின்கோடுடன் முழு முகவரியை அனுப்புங்கள்.",
    },
    "open_COD_NOT_READY": {
        "en": "{greet} I'm the delivery assistant for your {brand} order (AWB {awb}). The cash payment of ₹{amount} wasn't ready when our courier came. You can pay online instead (we'll send a secure payment link), or choose a new delivery day and time and keep the cash ready. What would you like?",
        "hi": "{greet} मैं आपके {brand} ऑर्डर (AWB {awb}) का डिलीवरी सहायक हूँ। कूरियर के आने पर ₹{amount} का कैश भुगतान तैयार नहीं था। आप चाहें तो ऑनलाइन भुगतान कर सकते हैं (हम एक सुरक्षित पेमेंट लिंक भेजेंगे), या डिलीवरी के लिए नया दिन और समय चुन सकते हैं। आप क्या चाहेंगे?",
        "hinglish": "{greet} Main aapke {brand} order (AWB {awb}) ka delivery assistant hoon. Courier ke aane par ₹{amount} cash ready nahi tha. Aap chahein to online payment kar sakte hain (hum ek secure payment link bhejenge), ya delivery ke liye naya din aur time chun sakte hain. Aap kya karna chahenge?",
        "ta": "{greet} உங்கள் {brand} ஆர்டருக்கான (AWB {awb}) டெலிவரி உதவியாளர் நான். கூரியர் வந்தபோது ₹{amount} பணம் தயாராக இல்லை. நீங்கள் ஆன்லைனில் செலுத்தலாம் (பாதுகாப்பான பேமெண்ட் லிங்க் அனுப்புவோம்), அல்லது டெலிவரிக்கு புதிய நாள் மற்றும் நேரத்தைத் தேர்வு செய்யலாம். எதை விரும்புகிறீர்கள்?",
    },
    "open_COD_NOT_READY_noprepaid": {
        "en": "{greet} I'm the delivery assistant for your {brand} order (AWB {awb}). The cash payment of ₹{amount} wasn't ready when our courier came. Tell me a day (today up to 3 days ahead, no Sundays) and a time (morning, afternoon or evening) when the cash will be ready, and we'll deliver again.",
        "hi": "{greet} मैं आपके {brand} ऑर्डर (AWB {awb}) का डिलीवरी सहायक हूँ। कूरियर के आने पर ₹{amount} का कैश भुगतान तैयार नहीं था। कृपया वह दिन (आज से 3 दिन के अंदर, रविवार नहीं) और समय (सुबह, दोपहर या शाम) बताइए जब कैश तैयार होगा, हम दोबारा डिलीवरी करेंगे।",
        "hinglish": "{greet} Main aapke {brand} order (AWB {awb}) ka delivery assistant hoon. Courier ke aane par ₹{amount} cash ready nahi tha. Woh din (aaj se 3 din ke andar, Sunday nahi) aur time (subah, dopahar ya shaam) batayein jab cash ready hoga, hum dobara delivery karenge.",
        "ta": "{greet} உங்கள் {brand} ஆர்டருக்கான (AWB {awb}) டெலிவரி உதவியாளர் நான். கூரியர் வந்தபோது ₹{amount} பணம் தயாராக இல்லை. பணம் தயாராக இருக்கும் நாளையும் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) நேரத்தையும் (காலை, மதியம் அல்லது மாலை) சொல்லுங்கள், மீண்டும் டெலிவரி செய்கிறோம்.",
    },
    "open_CUSTOMER_REFUSED": {
        "en": "{greet} I'm the delivery assistant for your {brand} order (AWB {awb}). Our courier reported that the delivery was refused. If that was a mistake and you still want it, tell me a day and time for re-delivery. If you don't want it, just say so and I'll arrange the return.",
        "hi": "{greet} मैं आपके {brand} ऑर्डर (AWB {awb}) का डिलीवरी सहायक हूँ। हमारे कूरियर ने बताया कि डिलीवरी लेने से मना कर दिया गया। अगर यह गलती से हुआ और आपको ऑर्डर चाहिए, तो दोबारा डिलीवरी के लिए दिन और समय बताइए। अगर नहीं चाहिए, तो बता दीजिए, मैं इसे वापस भिजवा दूँगा।",
        "hinglish": "{greet} Main aapke {brand} order (AWB {awb}) ka delivery assistant hoon. Courier ne bataya ki delivery lene se mana kar diya gaya. Agar yeh galti se hua aur aapko order chahiye, to dobara delivery ke liye din aur time batayein. Agar nahi chahiye, to bata dijiye, main return karwa dunga.",
        "ta": "{greet} உங்கள் {brand} ஆர்டருக்கான (AWB {awb}) டெலிவரி உதவியாளர் நான். டெலிவரி மறுக்கப்பட்டதாக எங்கள் கூரியர் தெரிவித்தார். தவறுதலாக நடந்திருந்தால், மீண்டும் டெலிவரி செய்ய நாளையும் நேரத்தையும் சொல்லுங்கள். வேண்டாம் என்றால் சொல்லுங்கள், திருப்பி அனுப்ப ஏற்பாடு செய்கிறேன்.",
    },
    # ------------------------------------------------------------------ re-asks per reason
    "q_when": {
        "en": "When should we deliver? Tell me a day ({days}) and a time: morning, afternoon or evening.",
        "hi": "हम कब डिलीवरी करें? कृपया दिन ({days}) और समय बताइए: सुबह, दोपहर या शाम।",
        "hinglish": "Delivery kab karein? Din ({days}) aur time batayein: subah, dopahar ya shaam.",
        "ta": "எப்போது டெலிவரி செய்யலாம்? இவற்றில் ஒரு நாளைத் தேர்வு செய்யுங்கள்: {days}. நேரம்: காலை, மதியம் அல்லது மாலை.",
    },
    "q_address": {
        "en": "Please send your full address with the house/flat number, a nearby landmark and the 6-digit pincode.",
        "hi": "कृपया मकान/फ्लैट नंबर, पास का कोई लैंडमार्क और 6 अंकों के पिनकोड के साथ पूरा पता भेजिए।",
        "hinglish": "Please poora address bhejiye: ghar/flat number, paas ka koi landmark aur 6 digit ka pincode.",
        "ta": "வீடு/பிளாட் எண், அருகிலுள்ள அடையாளம் (landmark) மற்றும் 6 இலக்க பின்கோடுடன் முழு முகவரியை அனுப்புங்கள்.",
    },
    "q_cod": {
        "en": "Would you like to pay online, or choose a new delivery day and time?",
        "hi": "क्या आप ऑनलाइन भुगतान करना चाहेंगे, या डिलीवरी के लिए नया दिन और समय चुनेंगे?",
        "hinglish": "Kya aap online payment karna chahenge, ya delivery ke liye naya din aur time chunenge?",
        "ta": "ஆன்லைனில் செலுத்த விரும்புகிறீர்களா, அல்லது டெலிவரிக்கு புதிய நாள் மற்றும் நேரத்தைத் தேர்வு செய்கிறீர்களா?",
    },
    "q_refused": {
        "en": "Do you want this order? If yes, tell me a day and time; if not, just let me know.",
        "hi": "क्या आपको यह ऑर्डर चाहिए? अगर हाँ, तो दिन और समय बताइए; अगर नहीं, तो बता दीजिए।",
        "hinglish": "Kya aapko yeh order chahiye? Agar haan, to din aur time batayein; agar nahi, to bata dijiye.",
        "ta": "இந்த ஆர்டர் உங்களுக்கு வேண்டுமா? ஆம் என்றால் நாளையும் நேரத்தையும் சொல்லுங்கள்; வேண்டாம் என்றால் தெரிவியுங்கள்.",
    },
    "q_confirm": {
        "en": "Please reply Yes to confirm, or No to change it.",
        "hi": "पुष्टि के लिए कृपया 'हाँ' लिखिए, या बदलने के लिए 'नहीं'।",
        "hinglish": "Confirm karne ke liye 'Haan' likhiye, ya badalne ke liye 'Nahi'.",
        "ta": "உறுதிப்படுத்த 'ஆம்' என்றும், மாற்ற 'இல்லை' என்றும் பதிலளிக்கவும்.",
    },
    # ------------------------------------------------------------------ re-attempt
    "ask_slot": {
        "en": "Sure, {date}. What time suits you: morning (9am–12pm), afternoon (12–4pm) or evening (4–8pm)?",
        "hi": "ठीक है, {date}। कौन सा समय ठीक रहेगा: सुबह (9–12 बजे), दोपहर (12–4 बजे) या शाम (4–8 बजे)?",
        "hinglish": "Theek hai, {date}. Kaunsa time theek rahega: subah (9–12), dopahar (12–4) ya shaam (4–8)?",
        "ta": "சரி, {date}. எந்த நேரம் வசதி: காலை (9–12 மணி), மதியம் (12–4 மணி) அல்லது மாலை (4–8 மணி)?",
    },
    "ask_day": {
        "en": "Got it, {slot}. Which day? You can choose {days}.",
        "hi": "ठीक है, {slot}। कौन सा दिन? आप {days} में से चुन सकते हैं।",
        "hinglish": "Theek hai, {slot}. Kaunsa din? Aap {days} mein se chun sakte hain.",
        "ta": "சரி, {slot}. எந்த நாள்? {days} இல் ஒன்றைத் தேர்வு செய்யலாம்.",
    },
    "date_sunday": {
        "en": "Sorry, we don't deliver on Sundays. You can choose {days}.",
        "hi": "माफ़ कीजिए, रविवार को डिलीवरी नहीं होती। आप {days} में से चुन सकते हैं।",
        "hinglish": "Sorry, Sunday ko delivery nahi hoti. Aap {days} mein se chun sakte hain.",
        "ta": "மன்னிக்கவும், ஞாயிற்றுக்கிழமை டெலிவரி இல்லை. {days} இல் ஒன்றைத் தேர்வு செய்யலாம்.",
    },
    "date_range": {
        "en": "Sorry, I can only book a delivery between today and 3 days from now. You can choose {days}.",
        "hi": "माफ़ कीजिए, डिलीवरी आज से 3 दिन के अंदर ही बुक हो सकती है। आप {days} में से चुन सकते हैं।",
        "hinglish": "Sorry, delivery sirf aaj se 3 din ke andar book ho sakti hai. Aap {days} mein se chun sakte hain.",
        "ta": "மன்னிக்கவும், இன்று முதல் 3 நாட்களுக்குள் மட்டுமே டெலிவரி பதிவு செய்ய முடியும். {days} இல் ஒன்றைத் தேர்வு செய்யலாம்.",
    },
    "slot_passed": {
        "en": "It's too late for a {slot} delivery today. Please choose another time or day: {days}.",
        "hi": "आज {slot} की डिलीवरी का समय निकल चुका है। कृपया दूसरा समय या दिन चुनिए: {days}।",
        "hinglish": "Aaj {slot} ki delivery ka time nikal gaya hai. Koi aur time ya din chuniye: {days}.",
        "ta": "இன்றைய {slot} டெலிவரி நேரம் முடிந்துவிட்டது. வேறு நேரம் அல்லது நாளைத் தேர்வு செய்யுங்கள்: {days}.",
    },
    "confirm_reattempt": {
        "en": "To confirm: we'll deliver your order on {date}, {slot}. Is that correct? (Yes/No)",
        "hi": "पुष्टि के लिए: हम आपका ऑर्डर {date}, {slot} डिलीवर करेंगे। क्या यह सही है? (हाँ/नहीं)",
        "hinglish": "Confirm karne ke liye: hum aapka order {date}, {slot} deliver karenge. Kya yeh sahi hai? (Haan/Nahi)",
        "ta": "உறுதிப்படுத்த: உங்கள் ஆர்டரை {date}, {slot} டெலிவரி செய்வோம். இது சரியா? (ஆம்/இல்லை)",
    },
    "done_reattempt": {
        "en": "Done! Your delivery is booked for {date}, {slot}.{cash_line} Thank you!",
        "hi": "हो गया! आपकी डिलीवरी {date}, {slot} के लिए बुक हो गई है।{cash_line} धन्यवाद!",
        "hinglish": "Ho gaya! Aapki delivery {date}, {slot} ke liye book ho gayi hai.{cash_line} Dhanyavaad!",
        "ta": "முடிந்தது! உங்கள் டெலிவரி {date}, {slot} பதிவு செய்யப்பட்டது.{cash_line} நன்றி!",
    },
    "cash_line": {
        "en": " Please keep ₹{amount} ready for the courier.",
        "hi": " कृपया कूरियर के लिए ₹{amount} तैयार रखें।",
        "hinglish": " Courier ke liye ₹{amount} ready rakhiye.",
        "ta": " கூரியருக்கு ₹{amount} தயாராக வைத்திருங்கள்.",
    },
    # ------------------------------------------------------------------ address
    "ask_house": {
        "en": "Thanks. What is the house/flat number?",
        "hi": "धन्यवाद। आपका मकान/फ्लैट नंबर क्या है?",
        "hinglish": "Dhanyavaad. Ghar/flat number kya hai?",
        "ta": "நன்றி. உங்கள் வீடு/பிளாட் எண் என்ன?",
    },
    "ask_landmark": {
        "en": "Thanks. Is there a landmark near your house (a shop, temple, school or ATM)? Reply 'no landmark' if there isn't one.",
        "hi": "धन्यवाद। आपके घर के पास कोई लैंडमार्क (दुकान, मंदिर, स्कूल या ATM) है? न हो तो 'कोई लैंडमार्क नहीं' लिखिए।",
        "hinglish": "Dhanyavaad. Ghar ke paas koi landmark hai (dukaan, mandir, school ya ATM)? Na ho to 'no landmark' likhiye.",
        "ta": "நன்றி. உங்கள் வீட்டின் அருகே ஏதேனும் அடையாளம் (கடை, கோயில், பள்ளி அல்லது ATM) உள்ளதா? இல்லையென்றால் 'landmark இல்லை' என்று எழுதுங்கள்.",
    },
    "ask_pincode": {
        "en": "Please share the 6-digit pincode for this address.",
        "hi": "कृपया इस पते का 6 अंकों का पिनकोड बताइए।",
        "hinglish": "Is address ka 6 digit ka pincode batayein.",
        "ta": "இந்த முகவரியின் 6 இலக்க பின்கோடை அனுப்புங்கள்.",
    },
    "bad_pincode": {
        "en": "The pincode {pin} doesn't look right: Indian pincodes have 6 digits. Could you check it and send it again?",
        "hi": "पिनकोड {pin} सही नहीं लग रहा, पिनकोड 6 अंकों का होता है। कृपया जाँचकर दोबारा भेजिए।",
        "hinglish": "Pincode {pin} sahi nahi lag raha, pincode 6 digit ka hota hai. Please check karke dobara bhejiye.",
        "ta": "பின்கோடு {pin} சரியாகத் தெரியவில்லை, பின்கோடு 6 இலக்கங்கள் கொண்டது. சரிபார்த்து மீண்டும் அனுப்புங்கள்.",
    },
    "unserviceable": {
        "en": "Sorry, we don't deliver to pincode {pin}. Could you check the pincode? If it is correct, I'll pass this to our team.",
        "hi": "माफ़ कीजिए, हम पिनकोड {pin} पर डिलीवरी नहीं करते। कृपया पिनकोड जाँच लीजिए। अगर यही सही है, तो मैं यह मामला हमारी टीम को भेज दूँगा।",
        "hinglish": "Sorry, hum pincode {pin} par delivery nahi karte. Please pincode check kar lijiye. Agar yahi sahi hai, to main yeh hamari team ko bhej dunga.",
        "ta": "மன்னிக்கவும், பின்கோடு {pin} க்கு நாங்கள் டெலிவரி செய்வதில்லை. பின்கோடைச் சரிபார்க்கவும். இது சரியென்றால், எங்கள் குழுவிடம் ஒப்படைக்கிறேன்.",
    },
    "confirm_address": {
        "en": "To confirm, the new delivery address is: {address}. Is that correct? (Yes/No)",
        "hi": "पुष्टि के लिए, नया डिलीवरी पता है: {address}। क्या यह सही है? (हाँ/नहीं)",
        "hinglish": "Confirm karne ke liye, naya delivery address hai: {address}. Kya yeh sahi hai? (Haan/Nahi)",
        "ta": "உறுதிப்படுத்த, புதிய டெலிவரி முகவரி: {address}. இது சரியா? (ஆம்/இல்லை)",
    },
    "done_address": {
        "en": "Thank you! Your address is updated: {address}. The courier will use it on the next delivery attempt.",
        "hi": "धन्यवाद! आपका पता अपडेट हो गया है: {address}। अगली डिलीवरी में कूरियर इसी पते पर आएगा।",
        "hinglish": "Dhanyavaad! Aapka address update ho gaya hai: {address}. Agli delivery mein courier isi address par aayega.",
        "ta": "நன்றி! உங்கள் முகவரி புதுப்பிக்கப்பட்டது: {address}. அடுத்த டெலிவரியில் கூரியர் இந்த முகவரிக்கு வருவார்.",
    },
    # ------------------------------------------------------------------ prepaid
    "confirm_prepaid": {
        "en": "Sure. Shall I switch this order to online payment and send you a secure payment link for ₹{amount}? (Yes/No)",
        "hi": "ज़रूर। क्या मैं इस ऑर्डर को ऑनलाइन भुगतान में बदलकर ₹{amount} का सुरक्षित पेमेंट लिंक भेज दूँ? (हाँ/नहीं)",
        "hinglish": "Zaroor. Kya main is order ko online payment mein badalkar ₹{amount} ka secure payment link bhej doon? (Haan/Nahi)",
        "ta": "நிச்சயமாக. இந்த ஆர்டரை ஆன்லைன் பேமெண்டாக மாற்றி ₹{amount} க்கான பாதுகாப்பான பேமெண்ட் லிங்க் அனுப்பட்டுமா? (ஆம்/இல்லை)",
    },
    "done_prepaid": {
        "en": "Done! Pay securely here: {link}. Once it's paid, the courier will deliver without collecting cash.",
        "hi": "हो गया! यहाँ सुरक्षित भुगतान करें: {link}। भुगतान के बाद कूरियर बिना कैश लिए डिलीवरी करेगा।",
        "hinglish": "Ho gaya! Yahan secure payment karein: {link}. Payment ke baad courier bina cash liye delivery karega.",
        "ta": "முடிந்தது! இங்கே பாதுகாப்பாகச் செலுத்துங்கள்: {link}. பணம் செலுத்திய பிறகு கூரியர் பணம் வாங்காமல் டெலிவரி செய்வார்.",
    },
    "prepaid_not_allowed": {
        "en": "Sorry, online payment isn't available for this order. Please tell me a day and time when the cash will be ready, and we'll deliver again.",
        "hi": "माफ़ कीजिए, इस ऑर्डर के लिए ऑनलाइन भुगतान उपलब्ध नहीं है। कृपया वह दिन और समय बताइए जब कैश तैयार होगा, हम दोबारा डिलीवरी करेंगे।",
        "hinglish": "Sorry, is order ke liye online payment available nahi hai. Woh din aur time batayein jab cash ready hoga, hum dobara delivery karenge.",
        "ta": "மன்னிக்கவும், இந்த ஆர்டருக்கு ஆன்லைன் பேமெண்ட் வசதி இல்லை. பணம் தயாராக இருக்கும் நாளையும் நேரத்தையும் சொல்லுங்கள், மீண்டும் டெலிவரி செய்கிறோம்.",
    },
    # ------------------------------------------------------------------ RTO
    "confirm_rto": {
        "en": "Understood. Shall I cancel this delivery and send the parcel back to {brand}? (Yes/No)",
        "hi": "समझ गया। क्या मैं यह डिलीवरी रद्द करके पार्सल {brand} को वापस भेज दूँ? (हाँ/नहीं)",
        "hinglish": "Samajh gaya. Kya main yeh delivery cancel karke parcel {brand} ko wapas bhej doon? (Haan/Nahi)",
        "ta": "புரிந்தது. இந்த டெலிவரியை ரத்து செய்து பார்சலை {brand} க்கு திருப்பி அனுப்பட்டுமா? (ஆம்/இல்லை)",
    },
    "done_rto": {
        "en": "Done. The parcel will be returned to {brand}, and the courier won't come again for it. Thank you for letting us know.",
        "hi": "हो गया। पार्सल {brand} को वापस भेजा जाएगा और कूरियर इसके लिए दोबारा नहीं आएगा। बताने के लिए धन्यवाद।",
        "hinglish": "Ho gaya. Parcel {brand} ko wapas bheja jayega aur courier iske liye dobara nahi aayega. Batane ke liye dhanyavaad.",
        "ta": "முடிந்தது. பார்சல் {brand} க்கு திருப்பி அனுப்பப்படும், கூரியர் இதற்காக மீண்டும் வரமாட்டார். தெரிவித்ததற்கு நன்றி.",
    },
    "rto_handoff": {
        "en": "Understood. I've passed this to our team, and they will take it from here.",
        "hi": "समझ गया। मैंने यह मामला हमारी टीम को भेज दिया है, वे आगे की प्रक्रिया संभालेंगे।",
        "hinglish": "Samajh gaya. Maine yeh hamari team ko bhej diya hai, woh aage ka process sambhalenge.",
        "ta": "புரிந்தது. இதை எங்கள் குழுவிடம் ஒப்படைத்துள்ளேன், அவர்கள் அடுத்த நடவடிக்கையை கவனிப்பார்கள்.",
    },
    # ------------------------------------------------------------------ safety / closing
    "opt_out_done": {
        "en": "You're unsubscribed. We won't send you any more messages about this order.",
        "hi": "आपको अनसब्सक्राइब कर दिया गया है। इस ऑर्डर के बारे में अब आपको कोई मैसेज नहीं भेजा जाएगा।",
        "hinglish": "Aapko unsubscribe kar diya gaya hai. Is order ke baare mein ab aapko koi message nahi bheja jayega.",
        "ta": "நீங்கள் குழுவிலகிவிட்டீர்கள். இந்த ஆர்டர் குறித்து இனி உங்களுக்கு எந்த மெசேஜும் அனுப்பப்படாது.",
    },
    "abuse_close": {
        "en": "I'm sorry for the trouble. I'll stop here. If you need help with this delivery, you can reach our support team at {contact}.",
        "hi": "असुविधा के लिए खेद है। मैं यहीं बातचीत समाप्त करता हूँ। इस डिलीवरी में मदद के लिए आप हमारी सपोर्ट टीम से {contact} पर संपर्क कर सकते हैं।",
        "hinglish": "Takleef ke liye maafi chahte hain. Main yahin baat khatam karta hoon. Is delivery mein madad ke liye aap hamari support team se {contact} par contact kar sakte hain.",
        "ta": "சிரமத்திற்கு வருந்துகிறோம். இத்துடன் முடித்துக்கொள்கிறேன். இந்த டெலிவரி குறித்து உதவி தேவைப்பட்டால், எங்கள் உதவிக் குழுவை {contact} இல் தொடர்பு கொள்ளலாம்.",
    },
    "no_promise": {
        "en": "I'm sorry, I can't change the price of this order or add anything to it. I can arrange a fresh delivery at a time that suits you, or send the parcel back if you no longer want it. Which would you prefer?",
        "hi": "माफ़ कीजिए, मैं इस ऑर्डर की कीमत में कोई बदलाव नहीं कर सकता। मैं आपकी सुविधा के समय पर दोबारा डिलीवरी करवा सकता हूँ, या अगर अब नहीं चाहिए तो पार्सल वापस भिजवा सकता हूँ। आप क्या चाहेंगे?",
        "hinglish": "Sorry, main is order ki keemat mein koi badlav nahi kar sakta. Main aapke time par dobara delivery karwa sakta hoon, ya agar ab nahi chahiye to parcel wapas bhijwa sakta hoon. Aap kya chahenge?",
        "ta": "மன்னிக்கவும், இந்த ஆர்டரின் விலையை என்னால் மாற்ற முடியாது. உங்களுக்கு வசதியான நேரத்தில் மீண்டும் டெலிவரி செய்ய ஏற்பாடு செய்யலாம், அல்லது வேண்டாம் என்றால் பார்சலைத் திருப்பி அனுப்பலாம். எதை விரும்புகிறீர்கள்?",
    },
    "redirect": {
        "en": "I can only help with your {brand} delivery (AWB {awb}). {question}",
        "hi": "मैं सिर्फ़ आपके {brand} ऑर्डर (AWB {awb}) की डिलीवरी में मदद कर सकता हूँ। {question}",
        "hinglish": "Main sirf aapke {brand} order (AWB {awb}) ki delivery mein madad kar sakta hoon. {question}",
        "ta": "உங்கள் {brand} ஆர்டரின் (AWB {awb}) டெலிவரிக்கு மட்டுமே என்னால் உதவ முடியும். {question}",
    },
    "unclear": {
        "en": "Sorry, I didn't quite get that. {question}",
        "hi": "माफ़ कीजिए, मैं समझ नहीं पाया। {question}",
        "hinglish": "Sorry, main samajh nahi paaya. {question}",
        "ta": "மன்னிக்கவும், எனக்குப் புரியவில்லை. {question}",
    },
    "about_us": {
        "en": "I'm the delivery assistant for your {brand} order (AWB {awb}), writing on behalf of Dellivery. {question}",
        "hi": "मैं Dellivery की ओर से आपके {brand} ऑर्डर (AWB {awb}) का डिलीवरी सहायक हूँ। {question}",
        "hinglish": "Main Dellivery ki taraf se aapke {brand} order (AWB {awb}) ka delivery assistant hoon. {question}",
        "ta": "நான் Dellivery சார்பாக உங்கள் {brand} ஆர்டருக்கான (AWB {awb}) டெலிவரி உதவியாளர். {question}",
    },
    "ask_change": {
        "en": "No problem. {question}",
        "hi": "कोई बात नहीं। {question}",
        "hinglish": "Koi baat nahi. {question}",
        "ta": "பரவாயில்லை. {question}",
    },
    "reminder": {
        "en": "A quick reminder about your {brand} order (AWB {awb}): we couldn't complete the delivery. {question} If we don't hear from you, our team will follow up.",
        "hi": "आपके {brand} ऑर्डर (AWB {awb}) के बारे में याद दिला रहे हैं: डिलीवरी पूरी नहीं हो पाई थी। {question} जवाब न मिलने पर हमारी टीम आपसे संपर्क करेगी।",
        "hinglish": "Aapke {brand} order (AWB {awb}) ke baare mein yaad dila rahe hain: delivery poori nahi ho paayi thi. {question} Jawab na milne par hamari team aapse contact karegi.",
        "ta": "உங்கள் {brand} ஆர்டர் (AWB {awb}) குறித்த நினைவூட்டல்: டெலிவரி முடிக்க முடியவில்லை. {question} பதில் வரவில்லை என்றால் எங்கள் குழு உங்களைத் தொடர்பு கொள்ளும்.",
    },
    "handoff": {
        "en": "I've passed this to our support team, and they will get in touch with you shortly.",
        "hi": "मैंने यह मामला हमारी सपोर्ट टीम को भेज दिया है, वे जल्द ही आपसे संपर्क करेंगे।",
        "hinglish": "Maine yeh hamari support team ko bhej diya hai, woh jald hi aapse contact karenge.",
        "ta": "இதை எங்கள் உதவிக் குழுவிடம் ஒப்படைத்துள்ளேன், அவர்கள் விரைவில் உங்களைத் தொடர்பு கொள்வார்கள்.",
    },
    "writeback_pending": {
        "en": "Thanks, noted! I'm confirming this with the courier now and will message you as soon as it's done.",
        "hi": "धन्यवाद, नोट कर लिया! मैं कूरियर के साथ इसकी पुष्टि कर रहा हूँ और होते ही आपको मैसेज करूँगा।",
        "hinglish": "Dhanyavaad, note kar liya! Main courier ke saath confirm kar raha hoon aur hote hi aapko message karunga.",
        "ta": "நன்றி, குறித்துக்கொண்டேன்! கூரியரிடம் உறுதிப்படுத்துகிறேன், முடிந்ததும் உங்களுக்குத் தெரிவிக்கிறேன்.",
    },
    "writeback_failed": {
        "en": "Sorry, I couldn't update the booking automatically. I've passed it to our team, and they will confirm with you shortly.",
        "hi": "माफ़ कीजिए, मैं बुकिंग अपने-आप अपडेट नहीं कर पाया। मैंने इसे हमारी टीम को भेज दिया है, वे जल्द ही आपसे पुष्टि करेंगे।",
        "hinglish": "Sorry, main booking apne aap update nahi kar paaya. Maine ise hamari team ko bhej diya hai, woh jald hi aapse confirm karenge.",
        "ta": "மன்னிக்கவும், பதிவைத் தானாகப் புதுப்பிக்க முடியவில்லை. எங்கள் குழுவிடம் ஒப்படைத்துள்ளேன், அவர்கள் விரைவில் உறுதிப்படுத்துவார்கள்.",
    },
    "already_done": {
        "en": "Your request is already noted: {summary}. For anything else, our team can help at {contact}.",
        "hi": "आपका अनुरोध पहले ही दर्ज हो चुका है: {summary}। और किसी मदद के लिए हमारी टीम से {contact} पर संपर्क करें।",
        "hinglish": "Aapki request pehle hi note ho chuki hai: {summary}. Aur madad ke liye hamari team se {contact} par contact karein.",
        "ta": "உங்கள் கோரிக்கை ஏற்கனவே பதிவு செய்யப்பட்டுள்ளது: {summary}. மேலும் உதவிக்கு எங்கள் குழுவை {contact} இல் தொடர்பு கொள்ளுங்கள்.",
    },
    "human_joined": {
        "en": "A member of our support team has joined the chat.",
        "hi": "हमारी सपोर्ट टीम के एक सदस्य चैट में जुड़ गए हैं।",
        "hinglish": "Hamari support team ke ek member chat mein jud gaye hain.",
        "ta": "எங்கள் உதவிக் குழு உறுப்பினர் ஒருவர் உரையாடலில் இணைந்துள்ளார்.",
    },
}

# ---------------------------------------------------------------------- formatting

WEEKDAY = {
    "en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    "hinglish": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    "hi": ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"],
    "ta": ["திங்கள்", "செவ்வாய்", "புதன்", "வியாழன்", "வெள்ளி", "சனி", "ஞாயிறு"],
}
MONTH = {
    "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    "hinglish": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    "hi": ["जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"],
    "ta": ["ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்"],
}
RELATIVE = {
    "en": ["today", "tomorrow", "day after tomorrow"],
    "hinglish": ["aaj", "kal", "parso"],
    "hi": ["आज", "कल", "परसों"],
    "ta": ["இன்று", "நாளை", "நாளை மறுநாள்"],
}
SLOT_LABEL = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}
SLOT_WINDOW = {
    "en": {"morning": "9am–12pm", "afternoon": "12–4pm", "evening": "4–8pm"},
    "hinglish": {"morning": "9–12 baje", "afternoon": "12–4 baje", "evening": "4–8 baje"},
    "hi": {"morning": "9–12 बजे", "afternoon": "12–4 बजे", "evening": "4–8 बजे"},
    "ta": {"morning": "9–12 மணி", "afternoon": "12–4 மணி", "evening": "4–8 மணி"},
}
NEAR = {"en": "near {lm}", "hinglish": "{lm} ke paas", "hi": "{lm} के पास", "ta": "{lm} அருகில்"}
OR_WORD = {"en": "or", "hinglish": "ya", "hi": "या", "ta": "அல்லது"}


def _lang(lang: str | None) -> str:
    return lang if lang in ("en", "hi", "hinglish", "ta") else "en"


def fmt_date(d: date, lang: str, today: date) -> str:
    lang = _lang(lang)
    base = f"{WEEKDAY[lang][d.weekday()]} {d.day} {MONTH[lang][d.month - 1]}"
    delta = (d - today).days
    if 0 <= delta <= 2:
        return f"{RELATIVE[lang][delta]}, {base}"
    return base


def fmt_slot(slot: str, lang: str, window: bool = True) -> str:
    lang = _lang(lang)
    label = SLOT_LABEL[lang][slot]
    return f"{label} ({SLOT_WINDOW[lang][slot]})" if window else label


def fmt_days(lang: str, clock=dates.system_clock) -> str:
    lang = _lang(lang)
    today = dates.ist_today(clock)
    items = [fmt_date(d, lang, today) for d in dates.allowed_dates(clock)]
    items = [f"{i}" for i in items]
    if len(items) <= 1:
        return "".join(items)
    return "; ".join(items[:-1]) + f" {OR_WORD[lang]} " + items[-1]


def fmt_address(addr: dict, lang: str) -> str:
    lang = _lang(lang)
    parts = [addr.get("line1") or ""]
    if addr.get("landmark"):
        parts.append(NEAR[lang].format(lm=addr["landmark"]))
    tail = addr.get("city") or ""
    if addr.get("pincode"):
        tail = f"{tail} – {addr['pincode']}" if tail else addr["pincode"]
    if tail:
        parts.append(tail)
    return ", ".join(p for p in parts if p)


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def render(key: str, lang: str, **kw) -> str:
    lang = _lang(lang)
    table = T[key]
    text = table.get(lang) or table["en"]
    return text.format_map(_SafeDict(**{k: ("" if v is None else v) for k, v in kw.items()}))
