import os 
import json 
import requests 
import time
from datetime import datetime, timedelta 
from dotenv import load_dotenv
from serpapi import GoogleSearch 
from google import genai

# 1. loading keys 
load_dotenv()
SERPAPI_KEY = os.getenv("SERPAPI_KEY")
RAPIDAPI_KEY =os.getenv("RAPIDAPI_KEY") #backup optional 2nd free api key 
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
DISCORD_WEBHOOK = os.getenv("DISCORD_WEBHOOK_URL")



def scout_with_serpapi(depart_date, return_date, origin="LHR", destination="SIN"):
    """Scout 1: Uses SerpAPI Google flights Engine (round-Trip) """
    params = {
        "engine": "google_flights",
        "type": "1",  # "1" means strictly round trip 
        "departure_id": origin,
        "arrival_id": destination, 
        "outbound_date": depart_date,
        "return_date": return_date,
        "currency": "GBP",
        "hl":"en",
        "exclude_airlines": "AI", #blocks air india 
        "api_key": SERPAPI_KEY
    }
    print(f"Querying SerpApi for {depart_date} -> {return_date}...")
    search = GoogleSearch(params)
    results = search.get_dict()

    if "error" in results: 
        print(f"SerpApi Error: {results['error']}")
        return[]

    # DEBUG: print what kjeys SerpApi returned
    print("SerpApi keys found: ", list(results.keys()))
    
    return results.get("best_flights", []) + results.get("other_flights", [])

def scout_with_rapidapi(depart_date, return_date, origin="LHR", destination="SIN"):
    """Scout 2: Backup Free Scout using RapidApi Google Flights"""
    if not RAPIDAPI_KEY:
        raise Exception("No RAPIDAPI_KEY in .env yet.")


    url = "https://google-flights2.p.rapidapi.com/api/v1/searchFlights"
    headers = {
        "x-rapidapi-key": RAPIDAPI_KEY,
        "x-rapidapi=host": "google-flights2.p.rapidapi.com"
    }
    params = {
        "departure_id": origin,
        "arrival_id": destination, 
        "outbound_date": depart_date,
        "return_date": return_date,
        "currency": "GBP"
    }

    resp = requests.get(url, headers=headers, params=params, timeout=15)
    resp.raise_for_status()
    data = resp.json().get("data", {})
    return data.get("itineraries", {}).get("topFlights", [])

def get_clean_flights(depart_date: str, return_date: str):
    """Tries SerpApi first, falls back to RapidAPI, and strips out Air India"""
    try:
        raw_flights = scout_with_serpapi(depart_date, return_date)
    except Exception as e:
        print(f"SerpApi issue ({e}), switching to RapidAPI backup...")
        raw_flights = scout_with_rapidapi(depart_date,return_date)

    #DEBUGG 1.0 see how many raw flights serpAPI returns
    print(f"Raw Flights found by SerpAPI: {len(raw_flights)}")

    safe_flights = []
    for item in raw_flights[:10]: #grabs 10 options
        legs = item.get("flights", [])

        #hard check: never allow air india or extreme 35+ hour travel times 
        has_air_india = any(
            "air india" in str (leg.get("airline", "")).lower() or
            str(leg.get("flight_number", "")).startswith("AI")
            for leg in legs 
        )

        if not has_air_india:
                #grab price and duration safely
            price = item.get("price", 0)
            total_mins = item.get("total_duration", 0)

            safe_flights.append({
                "price_gbp": price if price else "Check Link",
                "total_hours": round(total_mins / 60, 1) if isinstance(total_mins, (int,float)) and total_mins> 0 else "N/A",
                "airlines": list({leg.get("airline") for leg in legs if leg.get("airline")}),
                "layovers": [l.get("name") for l in item.get("layovers", []) if l.get("name")]
            })
        # check here later if theres a problem 


    #sort by cheapest price
    safe_flights.sort(key=lambda x: x["price_gbp"] if isinstance(x["price_gbp"], (int, float)) else 99999)
    return safe_flights[:3] #keeps top 3 cheapest for this date 


def compare_trip_lengths(depart_date_str: str):
    """Checks BOTH 1.5 Weeks (10days) and 2 Weeks(14 days) and finds the price difference"""
    depart_dt = datetime.fromisoformat(depart_date_str)

    return_10_days = (depart_dt + timedelta(days=10)).strftime("%Y-%m-%d")
    return_14_days = (depart_dt + timedelta(days=14)).strftime("%Y-%m-%d")

    print(f"\n-- Checking Departure: {depart_date_str} ---")
    print(f"1) 1.5 Week Trip ({depart_date_str} to {return_10_days})")
    flights_10d = get_clean_flights(depart_date_str, return_10_days)


    print(f"2) 2-Week Trip ({depart_date_str} to {return_14_days})")
    flights_14d = get_clean_flights(depart_date_str, return_14_days)

    # calculates cheapest price difference betweeen 2 lengths of journey

    cheapest_10d = flights_10d[0]["price_gbp"] if flights_10d else None
    cheapest_14d = flights_14d[0]["price_gbp"] if flights_14d else None 


    diff_summary = "N/A"
    if cheapest_10d and cheapest_14d:
        diff = cheapest_14d - cheapest_10d
        if diff > 0:
            diff_summary = f"2 weeks is £{diff} MORE expensive than 1.5 weeks (£{cheapest_14d} vs £{cheapest_10d})"
        elif diff < 0:
            diff_summary = f"2 weeks is £{abs(diff)} CHEAPER than 1.5 weeks (£{cheapest_14d} vs £{cheapest_10d})"
        else:
            diff_summary = f"Both durations cost the exact same (£{cheapest_10d})"

    diff_summary = diff_summary.encode('utf-8', errors='ignore').decode('utf-8')


    return {
        "departure_date" : depart_date_str,
        "price_comparison": diff_summary,
        "1.5_weeks_10_days": {"return_date": return_10_days, "top_flights": flights_10d},
        "2_weeks_14_days": {"return_date": return_14_days, "top_flights": flights_14d}
    }



# quick test
#if __name__ == "__main__":
  #  #test 1 date in my main window (April 2027)
  #  test_result = compare_trip_lengths("2026-11-28")
   # print("\nScout Result:")
  #  print(json.dumps(test_result, indent=2))


# ---- SECTION 3 : multi date scanner & gemini brain ---

def scan_flight_windows(date_list):
    """Scans a list of departure dates (comparing 1.5 weeks vs 2 weeks for each)"""
    all_results =[]
    for depart_date in date_list:
        result = compare_trip_lengths(depart_date)
        all_results.append(result)
    return all_results

def evaluate_with_gemini(flight_data):
    """Sends the scouted flights to Gemini to write your custom deal report"""
    client = genai.Client(api_key=GEMINI_API_KEY)
    
    clean_json = json.dumps(flight_data, indent=2, ensure_ascii=False)
    
    prompt = f"""
    You are J.A.R.V.I.S., the advanced, sophisticated AI tactical assistant speaking directly to Mr. Bantawa.
    Target: Flights from London (LHR/LGW) to Singapore (SIN).
    Here is today's telemetry data (Air India vectors have been purged):
    {clean_json}
    
    Format your debrief strictly according to these operational parameters:
    1. PERSONA: Address the user as "Sir" or "Mr. Bantawa" with an articulate, dry British AI persona.
    2. FISCAL THREATS: Under £800: "🎯 OPTIMAL TRAJECTORY (<£800)", £800-£1,000: "⚡ ACCEPTABLE (£800-£1,000)", Over £1,000: "⚠️ SUB-OPTIMAL (>£1,000)".
    3. Priority Flag - Reputable Chinese Carriers: Air China, China Eastern, China Southern, Hainan Airlines, Cathay Pacific, Shenzhen Airlines.
    4. For each departure date, present:
        - The absolute cheapest overall vector (fiscal baseline).
        - The top reputable Chinese carrier vector (prioritizing Air China if present), detailing price, total duration, and transit hub (e.g. PEK/PVG/CAN).
        - If no reputable Chinese carrier appears in today's telemetry for a given date, state: 'No competitive Chinese carrier vectors logged for this departure
    5. If the Chinese carrier option is competitive or offers superior duration/comfort compared to long 30+ hour budget layovers, highlight this as a Tactical Recommendation.
    6. CONSTRAINTS Keep the output clean, structured, and under 1,900 characters for Discord.
    """
    
    print("\nAsking J.A.R.V.I.S. to analyze your flights...")
    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model="gemini-3.6-flash",
                contents=prompt
            )
            return response.text
        except Exception as e:
            if "503" in str(e) and attempt < 2:
                print(f"[Telemetry Warning]: Model busy. Retrying in 3s... (Attempt {attempt + 1}/3)")
                time.sleep(3)
            else:
                raise e

def send_with_retry(chat_session, message_text, max_retries=3):
    """Retries request if a transient 503 high-demand error occurs."""
    for attempt in range(max_retries):
        try:
            return chat_session.send_message(message_text)
        except Exception as e:
            if "503" in str(e) and attempt < max_retries - 1:
                wait_time = (attempt +1) *4
                print(f"\n[Telemetry Warning]: High server demand. Retrying in 2s... (Attempt {attempt + 1}/{max_retries})")
                time.sleep(wait_time)
            else:
                raise e


#---------------- interactions with agent -----------------

def start_interactive_agent(initial_flight_data):
    """Starts a live 2-way tactical terminal session with J.A.R.V.I.S safely."""
    client = genai.Client(api_key=GEMINI_API_KEY)
    
    clean_json = json.dumps(initial_flight_data, indent=2, ensure_ascii=False)
    
    # 1. Print the initial briefing using a standard generate_content call (no tool-call clash)
    initial_prompt = f"""
    You are J.A.R.V.I.S., the advanced, sophisticated AI tactical assistant speaking directly to Mr. Bantawa.
    Here is today's telemetry data (Air India vectors have been purged):
    {clean_json}
    
    Deliver the initial tactical briefing addressing the user as "Sir" or "Mr. Bantawa" with a dry British AI persona.
    Classify prices: Under £800 = 🎯 OPTIMAL, £800-£1,000 = ⚡ ACCEPTABLE, Over £1,000 = ⚠️ SUB-OPTIMAL.
    """
    
    print("\nEstablishing uplink with J.A.R.V.I.S...")
    initial_response = client.models.generate_content(
        model="gemini-3.6-flash",
        contents=initial_prompt
    )
    print(f"\n================ J.A.R.V.I.S. BRIEFING ================\n{initial_response.text}\n=======================================================")

    # 2. Now initialize the persistent chat session with tools enabled for follow-up conversation
    system_instructions = """
    You are J.A.R.V.I.S., the advanced, sophisticated AI tactical assistant speaking directly to Mr. Bantawa.
    Address the user as "Sir" or "Mr. Bantawa" with an articulate, dry British AI persona.
    When the user asks to check new departure dates or trip lengths, use your available tools (`compare_trip_lengths` or `get_clean_flights`).
    """

    chat = client.chats.create(
    model="gemini-3.6-flash",
    config={
        "system_instruction": """
        You are J.A.R.V.I.S., assistant to Mr. Bantawa.
        You scout flights between London and Singapore.
        
        CRITICAL OPERATIONAL PARAMETER:
        All flight searches and target departure dates MUST default to the year 2027.
        Never generate outbound dates in 2025 or 2026.
        """
    }
)

    print("\n🎙️ Direct Comms Open! Speak to J.A.R.V.I.S. or command a new date scan (type 'quit' to close uplink).")
    while True:
        user_msg = input("\nMr. Bantawa: ")
        if user_msg.strip().lower() in ["quit", "exit", "q"]:
            signoff_text = "Powering down tactical telemetry display. Goodnight, Sir."
            print(f"\nJ.A.R.V.I.S.: {signoff_text}")
            
            # Relay shutdown signal to Discord
            send_discord_briefing(f"🛑 **Comms Uplink Terminated**\n\n**J.A.R.V.I.S.:**\n{signoff_text}")
            break
            
        try:
            response = send_with_retry(chat,user_msg)
            reply_text = response.text
            print(f"\nJ.A.R.V.I.S.:\n{reply_text}")
            
            # Relay standard conversation to Discord
            discord_log = f"**User Query:** {user_msg}\n\n**J.A.R.V.I.S.:**\n{reply_text}"
            send_discord_briefing(discord_log)
        except Exception as e:
            print(f"\n[Telemetry Interrupted]: {e}")



# --- SECTION 4: DISCORD DISPATCHER ---

DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL")
DISCORD_USER_ID = os.getenv("DISCORD_USER_ID")

def send_discord_briefing(report_text: str):
    """Transmits J.A.R.V.I.S.'s tactical intelligence debrief to Discord with a user ping"""
    if not DISCORD_WEBHOOK_URL:
        print("\n[Warning]: DISCORD_WEBHOOK_URL not found. Skipping dispatch")
        return 

    mention_prefix = f"<@{DISCORD_USER_ID}\n" if DISCORD_USER_ID else ""
    full_message = f"{mention_prefix}{report_text}"

    # Discord caps message at 2000 characers 
    if len(full_message) > 2000:
        full_message = full_message[:1990] + "\n... [Truncated]"
    payload = {
       
        "content": full_message,
        "allowed_mentions": {
            "parse": [],
            "users": [str(DISCORD_USER_ID)] if DISCORD_USER_ID else []
        }
    }

    response = requests.post(DISCORD_WEBHOOK_URL, json=payload)
    response.raise_for_status()
    print("[Uplink Established]: Tactical briefing delivered to Discord.")








# --- MAIN EXECUTION BLOCK (Always at the very bottom) ---
from datetime import datetime, timedelta

# --- WINDOW GENERATOR ---
from datetime import datetime

def get_daily_target_dates() -> list[str]:
    """Rotates April & May target dates based on weekday to stay within free quota."""
    weekday = datetime.now().weekday()  # Monday is 0, Sunday is 6
    
    rotation_map = {
        0: ["2027-04-01", "2027-04-08"], # Monday: Early April
        1: ["2027-04-15", "2027-04-22"], # Tuesday: Mid April
        2: ["2027-04-29", "2027-05-06"], # Wednesday: Late Apr / Early May
        3: ["2027-05-13", "2027-05-20"], # Thursday: Mid May
        4: ["2027-05-27"],               # Friday: Late May focus
        5: ["2027-04-01", "2027-04-15"], # Saturday: Weekend sweep (April)
        6: ["2027-05-06", "2027-05-20"], # Sunday: Weekend sweep (May)
    }
    
    return rotation_map.get(weekday, ["2027-04-01", "2027-05-06"])

# --- MAIN EXECUTION BLOCK ---
if __name__ == "__main__":
    # Generates dates spaced every 7 days from March 25 through May 31 (10 dates total)
    target_dates =  get_daily_target_dates()
    
    # 1. Gather flight telemetry
    scout_data = scan_flight_windows(target_dates)
    
    # 2. Generate and dispatch tactical briefing to Discord
    briefing = evaluate_with_gemini(scout_data)
    print("\n================ J.A.R.V.I.S. BRIEFING ================")
    print(briefing)
    print("=======================================================")
    send_discord_briefing(briefing)
    
    # 3. Only launch interactive loop if run locally (not inside GitHub Actions)
    if not os.getenv("CI"):
        start_interactive_agent(scout_data)
