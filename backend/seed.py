"""Sample data so the demo has content. These posts are SAMPLE content written for the prototype."""
from . import sql_db as db
from .database import SessionLocal
from .models import User, Listing

USERS = [("aarav", "Hill-station wanderer"), ("meera", "Solo traveller & foodie"), ("kabir", "Weekend trekker")]

POSTS = [
    ("aarav", "Manali in April: what I wish I knew", "Manali", "budget",
     "April is the best time to visit Manali, with clear skies and open roads. You should book a homestay in Old Manali "
     "for Rs 1,200 per night instead of the hotels on Mall Road. Avoid the taxi union rates for Solang Valley; "
     "a shared cab costs about Rs 300. Carry a power bank because evening power cuts are common."),
    ("meera", "Solo in Manali: hostels and cafes", "Manali", "solo",
     "I travelled solo and stayed at a hostel for Rs 600 a night. Try the cafes in Old Manali for breakfast. "
     "Don't book Rohtang tours from touts near the bus stand, they are overpriced. Make sure you carry cash because ATMs run out."),
    ("kabir", "Hampta Pass trek notes", "Manali", "trekking",
     "The Hampta Pass trek is best in June to September. You should acclimatise for a day before starting. "
     "Pack warm layers because nights get very cold even in summer. A guided trek costs about Rs 12,000 for 5 days."),
    ("aarav", "Rishikesh on a budget", "Rishikesh", "budget",
     "Rishikesh is cheap if you stay on the Laxman Jhula side, with rooms from Rs 500. Best months are February to April "
     "and September to November. Avoid rafting operators with no safety gear, which is a common mistake. "
     "Try the thali near the Ram Jhula bridge for Rs 150."),
    ("meera", "Yoga and cafes in Rishikesh", "Rishikesh", "food",
     "Rishikesh has great cafes for breakfast and the food is vegetarian only. I recommend sunrise yoga by the Ganga. "
     "Wifi is decent in most cafes, so remote work is possible. Don't skip the evening aarti at Triveni Ghat."),
    ("kabir", "Jibhi: peaceful and cheap for remote work", "Jibhi", "remote-work",
     "Jibhi is a quiet village in the Tirthan area, perfect for a workation. Wifi works in most homestays and rooms cost Rs 1,000 "
     "to Rs 1,800. Book early in May and October. Carry a mobile hotspot as a backup because the internet drops in the rain."),
    ("meera", "Getting to Jibhi by bus", "Jibhi", "transport",
     "Take the overnight bus to Aut and then a local bus to Jibhi. You should book the bus a day ahead in peak season. "
     "Avoid arriving at night because local transport is limited. The bus costs about Rs 900."),
    ("aarav", "Goa in monsoon", "Goa", "budget",
     "Goa in the monsoon is very cheap, with hotels at Rs 1,500 a night and quiet beaches. Avoid water sports in July as they are closed. "
     "Try the local fish thali in Panjim. The best season for crowds and nightlife is December."),
]

LISTINGS = [
    ("Manali", "stay", "Old Manali Riverside Homestay", "Family-run homestay with mountain views and breakfast.", "From Rs 1,500/night", True),
    ("Manali", "tour", "Solang Valley Day Trip", "Guided day trip with transport included.", "Rs 1,800/person", False),
    ("Manali", "gear", "Trekking Essentials Kit", "Rain jacket, gloves and a day pack.", "Rs 3,200", False),
    ("Rishikesh", "stay", "Ganga View Hostel", "Social hostel near Laxman Jhula.", "From Rs 600/night", False),
    ("Rishikesh", "tour", "Guided Rafting (Certified)", "Safety-certified rafting with gear provided.", "Rs 1,200/person", True),
    ("Jibhi", "stay", "Tirthan Workation Cottage", "Cottage with wifi and a desk setup.", "From Rs 1,600/night", True),
    ("Goa", "stay", "Panjim Heritage Guesthouse", "Quiet guesthouse close to the old town.", "From Rs 1,500/night", False),
]


def seed_if_empty():
    """Seed the SQLAlchemy database once; safe to call repeatedly."""
    with SessionLocal() as session:
        if session.query(User.id).first() is not None:
            return

    ids = {}
    for name, bio in USERS:
        ids[name] = db.create_user(name, "demo1234", bio)

    for user, title, dest, cat, body in POSTS:
        db.create_post(ids[user], title, body, dest, cat, [dest.lower(), cat])

    with SessionLocal() as session:
        for dest, kind, name, desc, price, sponsored in LISTINGS:
            session.add(Listing(
                destination=dest,
                kind=kind,
                name=name,
                description=desc,
                price_text=price,
                affiliate_url="#",
                sponsored=bool(sponsored),
            ))
        session.commit()

    for post_id, usernames in {
        1: ["meera", "kabir"],
        3: ["aarav"],
        4: ["meera", "kabir"],
        6: ["aarav", "meera"],
    }.items():
        for username in usernames:
            db.toggle_like(ids[username], post_id)
