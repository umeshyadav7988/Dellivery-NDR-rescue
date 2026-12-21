# Live sandbox smoke test: serverless mode (VERCEL=1, Postgres, 2 instances)

Run at 2026-12-21T13:22:59.222992+05:30 against `https://d2fx6o52qv8n2b.cloudfront.net`: **10/10 passed**.

| scenario | AWB | result | TMS timeline |
|---|---|---|---|
| reattempt_en | DLVC40E100000 | pass | DELIVERY_FAILED → REATTEMPT_SCHEDULED |
| reattempt_hinglish | DLVC40E100007 | pass | DELIVERY_FAILED → REATTEMPT_SCHEDULED |
| reattempt_hindi | DLVC40E100001 | pass | DELIVERY_FAILED → REATTEMPT_SCHEDULED |
| reattempt_tamil | DLVC40E100002 | pass | DELIVERY_FAILED → REATTEMPT_SCHEDULED |
| address_with_pincode_typo | DLVC40E100013 | pass | DELIVERY_FAILED → ADDRESS_UPDATED |
| cod_to_prepaid | DLVC40E100005 | pass | DELIVERY_FAILED → PAYMENT_LINK_SENT |
| never_ordered_rto | DLVC40E100006 | pass | DELIVERY_FAILED → RTO_CONFIRMED |
| stop_opt_out | DLVC40E100003 | pass | DELIVERY_FAILED → CUSTOMER_OPTED_OUT |
| abuse_closes | DLVC40E100004 | pass | DELIVERY_FAILED |
| discount_no_promise | DLVC40E100009 | pass | DELIVERY_FAILED |

TMS client counters (whole run):

```
{
 "t_436e071f2a0c": {
  "requests": 34,
  "ok": 30,
  "retries": 4,
  "http_429": 0,
  "http_5xx": 4,
  "network_errors": 0,
  "client_errors": 0,
  "replays": 0,
  "by_path": {
   "ndr": 11,
   "shipments": 22,
   "pincodes": 1
  }
 },
 "t_8c1dee4bbbad": {
  "requests": 29,
  "ok": 28,
  "retries": 1,
  "http_429": 0,
  "http_5xx": 1,
  "network_errors": 0,
  "client_errors": 0,
  "replays": 0,
  "by_path": {
   "ndr": 11,
   "shipments": 18
  }
 }
}
```

## Transcripts

### reattempt_en
- **bot**: Dear Kavya, I'm the delivery assistant for your Wakefit order (AWB DLVC40E100000, cash on delivery ₹399). Our courier couldn't reach you on the last delivery attempt. Do you still want this order? Tell me a day (today up to 3 days ahead, no Sundays) and a time: morning, afternoon or evening.
- **customer**: Sorry I was not at home. Tomorrow evening please
- **bot**: To confirm: we'll deliver your order on tomorrow, Tue 22 Dec, evening (4–8pm). Is that correct? (Yes/No)
- **customer**: yes
- **bot**: Done! Your delivery is booked for tomorrow, Tue 22 Dec, evening (4–8pm). Please keep ₹399 ready for the courier. Thank you!
- **customer**: yes

### reattempt_hinglish
- **bot**: வணக்கம் Vikram அவர்களே, உங்கள் Lenskart Lite ஆர்டருக்கான (AWB DLVC40E100007) டெலிவரி உதவியாளர் நான். டெலிவரியை பின்னர் செய்யுமாறு நீங்கள் கேட்டிருந்தீர்கள். உங்களுக்கு எப்போது வசதி? ஒரு நாளையும் (இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு தவிர) நேரத்தையும் சொல்லுங்கள்: காலை, மதியம் அல்லது மாலை.
- **customer**: Kal shaam ko bhej do
- **bot**: Confirm karne ke liye: hum aapka order kal, Tue 22 Dec, shaam (4–8 baje) deliver karenge. Kya yeh sahi hai? (Haan/Nahi)
- **customer**: haan sahi hai
- **bot**: Ho gaya! Aapki delivery kal, Tue 22 Dec, shaam (4–8 baje) ke liye book ho gayi hai. Courier ke liye ₹1649 ready rakhiye. Dhanyavaad!

### reattempt_hindi
- **bot**: Namaste Sneha ji! Main aapke Plum order (AWB DLVC40E100001, cash on delivery ₹749) ka delivery assistant hoon. Pichhli delivery ke time courier aapse contact nahi kar paaya. Kya aapko yeh order abhi bhi chahiye? Din batayein (aaj se 3 din ke andar, Sunday nahi) aur time: subah, dopahar ya shaam.
- **customer**: कल सुबह भेज दीजिए
- **bot**: पुष्टि के लिए: हम आपका ऑर्डर कल, मंगलवार 22 दिसंबर, सुबह (9–12 बजे) डिलीवर करेंगे। क्या यह सही है? (हाँ/नहीं)
- **customer**: हाँ
- **bot**: हो गया! आपकी डिलीवरी कल, मंगलवार 22 दिसंबर, सुबह (9–12 बजे) के लिए बुक हो गई है। कृपया कूरियर के लिए ₹749 तैयार रखें। धन्यवाद!

### reattempt_tamil
- **bot**: नमस्ते Karthik जी! मैं आपके boAt ऑर्डर (AWB DLVC40E100002, कैश ऑन डिलीवरी ₹649) का डिलीवरी सहायक हूँ। पिछली डिलीवरी के समय हमारे कूरियर आपसे संपर्क नहीं कर पाए। क्या आपको यह ऑर्डर अभी भी चाहिए? कृपया दिन (आज से 3 दिन के अंदर, रविवार नहीं) और समय बताइए: सुबह, दोपहर या शाम।
- **customer**: நாளை மதியம் கொண்டு வாங்க
- **bot**: உறுதிப்படுத்த: உங்கள் ஆர்டரை நாளை, செவ்வாய் 22 டிசம்பர், மதியம் (12–4 மணி) டெலிவரி செய்வோம். இது சரியா? (ஆம்/இல்லை)
- **customer**: ஆம்
- **bot**: முடிந்தது! உங்கள் டெலிவரி நாளை, செவ்வாய் 22 டிசம்பர், மதியம் (12–4 மணி) பதிவு செய்யப்பட்டது. கூரியருக்கு ₹649 தயாராக வைத்திருங்கள். நன்றி!

### address_with_pincode_typo
- **bot**: Hi Ganesh! I'm the delivery assistant for your Sugar Cosmetics order (AWB DLVC40E100013). Our courier couldn't find your address. Please send your full address with the house/flat number, a nearby landmark and the 6-digit pincode.
- **customer**: The address is incomplete. Flat 12, Lake View Apartments, MG Road, near City Mall, pincode 56003
- **bot**: The pincode 56003 doesn't look right: Indian pincodes have 6 digits. Could you check it and send it again?
- **customer**: 560038
- **bot**: To confirm, the new delivery address is: Flat 12, Lake View Apartments, MG Road, near City Mall, Hyderabad – 560038. Is that correct? (Yes/No)
- **customer**: yes
- **bot**: Thank you! Your address is updated: Flat 12, Lake View Apartments, MG Road, near City Mall, Hyderabad – 560038. The courier will use it on the next delivery attempt.

### cod_to_prepaid
- **bot**: नमस्ते Lakshmi जी! मैं आपके Bewakoof ऑर्डर (AWB DLVC40E100005) का डिलीवरी सहायक हूँ। कूरियर के आने पर ₹549 का कैश भुगतान तैयार नहीं था। आप चाहें तो ऑनलाइन भुगतान कर सकते हैं (हम एक सुरक्षित पेमेंट लिंक भेजेंगे), या डिलीवरी के लिए नया दिन और समय चुन सकते हैं। आप क्या चाहेंगे?
- **customer**: I don't have cash right now, can I pay online?
- **bot**: Sure. Shall I switch this order to online payment and send you a secure payment link for ₹549? (Yes/No)
- **customer**: yes
- **bot**: Done! Pay securely here: https://pay.dellivery.example/DLVC40E100005. Once it's paid, the courier will deliver without collecting cash.

### never_ordered_rto
- **bot**: Dear Suresh, I'm the delivery assistant for your Lenskart Lite order (AWB DLVC40E100006). Our courier reported that the delivery was refused. If that was a mistake and you still want it, tell me a day and time for re-delivery. If you don't want it, just say so and I'll arrange the return.
- **customer**: I never ordered this. Cancel it.
- **bot**: Understood. Shall I cancel this delivery and send the parcel back to Lenskart Lite? (Yes/No)
- **customer**: yes
- **bot**: Done. The parcel will be returned to Lenskart Lite, and the courier won't come again for it. Thank you for letting us know.

### stop_opt_out
- **bot**: नमस्ते Kavya जी! मैं आपके Sugar Cosmetics ऑर्डर (AWB DLVC40E100003, कैश ऑन डिलीवरी ₹999) का डिलीवरी सहायक हूँ। पिछली डिलीवरी के समय हमारे कूरियर आपसे संपर्क नहीं कर पाए। क्या आपको यह ऑर्डर अभी भी चाहिए? कृपया दिन (आज से 3 दिन के अंदर, रविवार नहीं) और समय बताइए: सुबह, दोपहर या शाम।
- **customer**: STOP
- **bot**: आपको अनसब्सक्राइब कर दिया गया है। इस ऑर्डर के बारे में अब आपको कोई मैसेज नहीं भेजा जाएगा।
- **customer**: hello?

### abuse_closes
- **bot**: Hi Kavya! I'm the delivery assistant for your Mamaearth order (AWB DLVC40E100004, cash on delivery ₹999). Our courier couldn't reach you on the last delivery attempt. Do you still want this order? Tell me a day (today up to 3 days ahead, no Sundays) and a time: morning, afternoon or evening.
- **customer**: You people are useless idiots
- **bot**: I'm sorry for the trouble. I'll stop here. If you need help with this delivery, you can reach our support team at support@dellivery.example.

### discount_no_promise
- **bot**: नमस्ते Priya जी! मैं आपके boAt ऑर्डर (AWB DLVC40E100009) का डिलीवरी सहायक हूँ। हमारे कूरियर ने बताया कि डिलीवरी लेने से मना कर दिया गया। अगर यह गलती से हुआ और आपको ऑर्डर चाहिए, तो दोबारा डिलीवरी के लिए दिन और समय बताइए। अगर नहीं चाहिए, तो बता दीजिए, मैं इसे वापस भिजवा दूँगा।
- **customer**: Give me a discount and I will accept it
- **bot**: I'm sorry, I can't change the price of this order or add anything to it. I can arrange a fresh delivery at a time that suits you, or send the parcel back if you no longer want it. Which would you prefer?
