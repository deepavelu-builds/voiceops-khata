"""Resets the demo shop 'Sharma Kirana' with sample customers and stock, and clears the ledger.

Run from the project folder:  python -m app.seed_demo
All names, phone numbers and amounts are made up for the demo.
"""
from app.tools.store import _shop

CUSTOMERS = {
    "ramesh": {"name": "Ramesh", "aliases": ["ramesh", "ramesh ji", "रमेश", "ரமேஷ்"],
               "phone_last4": "4521", "credit_limit": 2000, "balance": 450},
    "murugan": {"name": "Murugan", "aliases": ["murugan", "murugan anna", "मुरुगन", "முருகன்"],
                "phone_last4": "7788", "credit_limit": 1500, "balance": 1200},
    "priya": {"name": "Priya", "aliases": ["priya", "priya didi", "प्रिया", "பிரியா"],
              "phone_last4": "3310", "credit_limit": 1000, "balance": 0},
    "suresh": {"name": "Suresh", "aliases": ["suresh", "suresh bhai", "सुरेश", "சுரேஷ்"],
               "phone_last4": "9902", "credit_limit": 500, "balance": 480},
}

INVENTORY = {
    "rice": {"name": "Rice", "unit": "kg", "price": 60, "stock": 50,
             "aliases": ["rice", "chawal", "chaawal", "arisi", "चावल", "அரிசி"]},
    "atta": {"name": "Atta", "unit": "kg", "price": 45, "stock": 40,
             "aliases": ["atta", "aata", "wheat flour", "gehun atta", "आटा", "கோதுமை மாவு"]},
    "sugar": {"name": "Sugar", "unit": "kg", "price": 44, "stock": 30,
              "aliases": ["sugar", "cheeni", "chini", "shakkar", "sakkarai", "चीनी", "शक्कर", "சர்க்கரை"]},
    "toor-dal": {"name": "Toor Dal", "unit": "kg", "price": 140, "stock": 20,
                 "aliases": ["dal", "toor dal", "arhar dal", "paruppu", "दाल", "பருப்பு"]},
    "oil": {"name": "Sunflower Oil", "unit": "litre", "price": 160, "stock": 15,
            "aliases": ["oil", "tel", "sunflower oil", "ennai", "तेल", "எண்ணெய்"]},
    "milk": {"name": "Milk", "unit": "packet", "price": 30, "stock": 25,
             "aliases": ["milk", "doodh", "paal", "दूध", "பால்"]},
    "maggi": {"name": "Maggi", "unit": "packet", "price": 14, "stock": 60,
              "aliases": ["maggi", "noodles", "मैगी"]},
    "tea": {"name": "Tea Powder", "unit": "packet", "price": 120, "stock": 12,
            "aliases": ["tea", "chai", "chai patti", "tea powder", "theyilai", "चाय", "டீ"]},
}


def main():
    shop = _shop()
    shop.set({"name": "Sharma Kirana Store", "city": "Demo"})
    for doc_id, data in CUSTOMERS.items():
        shop.collection("customers").document(doc_id).set(data)
    for doc_id, data in INVENTORY.items():
        shop.collection("inventory").document(doc_id).set(data)
    deleted = 0
    for name in ("ledger", "receipts"):
        for doc in shop.collection(name).stream():
            doc.reference.delete()
            deleted += 1
    print(f"Seeded {len(CUSTOMERS)} customers, {len(INVENTORY)} items; cleared {deleted} ledger entries.")


if __name__ == "__main__":
    main()
