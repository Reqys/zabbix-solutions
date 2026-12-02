#!/usr/bin/env python3

import requests
import json
import smtplib
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
import sys
import re
from dotenv import load_dotenv
import os
import logging
from datetime import datetime

# Load environment variables
load_dotenv()

# Zabbix API details
ZABBIX_URL = os.getenv("ZABBIX_URL", "http://your-zabbix-server/zabbix/")  # Set ZABBIX_URL in .env
ZABBIX_API = f"{ZABBIX_URL}api_jsonrpc.php"

# Use environment variables for sensitive data
ZABBIX_API_TOKEN = os.getenv("ZABBIX_API_TOKEN")
ZABBIX_USER = os.getenv("ZABBIX_USER")
ZABBIX_PASSWORD = os.getenv("ZABBIX_PASSWORD")
RECIPIENT_EMAIL = os.getenv("RECIPIENT_EMAIL", "alerts@example.com")  # Default email if not set

# Set up logging
log_file = "/tmp/zabbix_graph_sender.log"
logging.basicConfig(filename=log_file,
    level=logging.DEBUG,
    format='%(asctime)s - %(levelname)s - %(message)s'
)

def log_debug(message):
    """Log debug message to both file and stdout"""
    print(message)
    logging.debug(message)

def validate_item_id(item_id):
    """Validate that the item_id is a positive integer."""
    if not isinstance(item_id, str):
        return False
    if not re.match(r'^\d+$', item_id):
        return False
    if int(item_id) <= 0:
        return False
    return True

def get_zabbix_macros():
    """Fetch SMTP credentials from Zabbix global macros using API Token."""
    payload = {
        "jsonrpc": "2.0",
        "method": "usermacro.get",
        "params": {
            "output": "extend",
            "globalmacro": True
        },
        "id": 2
    }
    
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {ZABBIX_API_TOKEN}"
    }
    
    try:
        response = requests.post(
            ZABBIX_API,
            json=payload,
            headers=headers,
            verify=True,
            timeout=30
        )
        response.raise_for_status()
    except requests.exceptions.SSLError:
        print("❌ SSL verification failed. Check your SSL certificates and ensure the Zabbix URL is correct.")
        return None
    except requests.exceptions.Timeout:
        print("❌ Request timed out. Check your network connection and Zabbix server status.")
        return None
    except requests.exceptions.RequestException as e:
        print(f"❌ Request failed: {str(e)}. Please check the API endpoint and your network connection.")
        return None

    try:
        result = response.json()
        if "result" in result and result["result"]:
            macros = {macro.get("macro", "UNKNOWN"): macro.get("value", "❌ NOT FOUND") for macro in result["result"]}
            return (
                macros.get("{$SMTP_USER}", None),
                macros.get("{$SMTP_PASSWORD}", None),
                macros.get("{$SMTP_SERVER}", None),
                macros.get("{$SMTP_PORT}", None),
            )
        else:
            print(f"❌ API Error: {result}")
            return None
    except json.JSONDecodeError:
        print("❌ Failed to parse macro response from Zabbix API. Ensure the API response is in JSON format.")
        return None

def get_item_info(item_id):
    """Get information about the item to determine the appropriate graph type."""
    if not validate_item_id(item_id):
        log_debug(f"❌ Invalid item ID: {item_id}. Must be a positive integer.")
        return None
    
    payload = {
        "jsonrpc": "2.0",
        "method": "item.get",
        "params": {
            "output": ["itemid", "name", "key_", "hostid", "value_type", "units"],
            "itemids": item_id,
            "selectHosts": ["host", "name"]
        },
        "auth": ZABBIX_API_TOKEN,
        "id": 1
    }
    
    headers = {
        "Content-Type": "application/json"
    }
    
    try:
        log_debug(f"Getting item info for item ID: {item_id}")
        response = requests.post(
            ZABBIX_API,
            json=payload,
            headers=headers,
            verify=False,
            timeout=30
        )
        response.raise_for_status()
        result = response.json()
        
        if "result" in result and result["result"]:
            item_info = result["result"][0]
            log_debug(f"Item info retrieved: {json.dumps(item_info)}")
            return item_info
        else:
            log_debug(f"❌ No item found with ID {item_id}")
            return None
    except Exception as e:
        log_debug(f"❌ Error getting item info: {str(e)}")
        return None

def find_percentage_disk_space_item(host_id, original_item_id):
    """Find a percentage disk space item for the given host."""
    log_debug(f"Looking for percentage disk space items for host ID {host_id}")
    
    payload = {
        "jsonrpc": "2.0",
        "method": "item.get",
        "params": {
            "output": ["itemid", "name", "key_", "units"],
            "hostids": host_id,
            "search": {
                "key_": "vfs.fs"
            },
            "searchWildcardsEnabled": True,
            "filter": {
                "units": "%"
            },
            "sortfield": "name"
        },
        "auth": ZABBIX_API_TOKEN,
        "id": 1
    }
    
    headers = {
        "Content-Type": "application/json"
    }
    
    try:
        response = requests.post(
            ZABBIX_API,
            json=payload,
            headers=headers,
            verify=False,
            timeout=30
        )
        
        result = response.json()
        
        if "result" in result and result["result"]:
            log_debug(f"Found {len(result['result'])} percentage disk space items")
            
            # If the original item has a filesystem path, try to find a matching percentage item
            original_item = get_item_info(original_item_id)
            if original_item and "key_" in original_item:
                original_key = original_item["key_"]
                
                # Extract filesystem path if present
                fs_path_match = re.search(r'vfs\.fs\.[^,]*\[([^,]+)', original_key)
                if fs_path_match:
                    fs_path = fs_path_match.group(1)
                    log_debug(f"Original item has filesystem path: {fs_path}")
                    
                    # Look for percentage items with the same filesystem path
                    for item in result["result"]:
                        if fs_path in item.get("key_", ""):
                            log_debug(f"Found matching percentage item: {item['name']} (ID: {item['itemid']})")
                            return item["itemid"]
            
            # If no matching item found or original item doesn't have a filesystem path,
            # return the first percentage disk space item
            log_debug(f"Using first available percentage item: {result['result'][0]['name']}")
            return result["result"][0]["itemid"]
        else:
            log_debug(f"No percentage disk space items found for host ID {host_id}")
            return None
    except Exception as e:
        log_debug(f"❌ Error finding percentage disk space item: {str(e)}")
        return None

def get_graph_for_item(item_id, trigger_id=None):
    """Fetch graph from Zabbix Web UI using the appropriate graph type based on the item."""
    # Validate item_id before proceeding
    if not validate_item_id(item_id):
        print("❌ Invalid item ID. Must be a positive integer.")
        return None
    
    # Get item information to determine the appropriate graph type
    item_info = get_item_info(item_id)
    if not item_info:
        log_debug(f"❌ Could not retrieve item information for item ID {item_id}")
        # Fall back to default graph if item info can't be retrieved
        return get_default_graph(item_id)
    
    # Check if the item is related to disk space
    item_key = item_info.get("key_", "").lower()
    item_name = item_info.get("name", "").lower()
    host_id = item_info.get("hostid")
    units = item_info.get("units", "")
    
    # More specific check for disk space items
    is_disk_space = False
    if (("disk space" in item_name) or ("space" in item_name and "disk" in item_name) or
        ("fs[" in item_key) or ("vfs.fs" in item_key) or
        ("used space" in item_name) or ("free space" in item_name) or
        ("disk usage" in item_name)):
        is_disk_space = True
        log_debug(f"Item appears to be disk space-related.")
    
    if is_disk_space:
        # For disk space items, check if there's a percentage version available
        if "%" in units:
            log_debug(f"Item already has percentage units, using it directly.")
            return get_default_graph(item_id)
        else:
            # Try to find a percentage disk space item for the same host
            percentage_item_id = find_percentage_disk_space_item(host_id, item_id)
            if percentage_item_id:
                log_debug(f"Found percentage disk space item (ID: {percentage_item_id}), using it instead.")
                return get_default_graph(percentage_item_id)
            else:
                log_debug(f"No percentage disk space item found, using original item.")
                return get_default_graph(item_id)
    elif "memory" in item_key or "memory" in item_name or "mem" in item_key:
        log_debug(f"Item appears to be memory-related. Using filled graph.")
        return get_filled_graph(item_id)
    else:
        # For all other items including CPU, use default line graph
        log_debug(f"Using default graph type for item.")
        return get_default_graph(item_id)

def get_default_graph(item_id):
    """Get the default line graph for an item."""
    session = requests.Session()

    try:
        # 🔹 Step 1: Log in to Zabbix Web UI
        login_data = {
            "name": ZABBIX_USER,
            "password": ZABBIX_PASSWORD,
            "enter": "Sign in"
        }

        login_response = session.post(f"{ZABBIX_URL}index.php", data=login_data)

        if login_response.status_code != 200:
            print("❌ Login failed:", login_response.text)
            return None

        # 🔹 Step 2: Fetch the default line graph
        graph_url = f"{ZABBIX_URL}chart.php?itemids[]={item_id}&width=800&height=400&period=3600"
        
        log_debug(f"Requesting default graph with URL: {graph_url}")
        
        response = session.get(graph_url, stream=True)
        return process_graph_response(response)
    except Exception as e:
        print(f"❌ Failed to fetch graph: {str(e)}. Ensure the Zabbix server is accessible and the item ID is correct.")
        return None
    finally:
        session.close()

def get_filled_graph(item_id):
    """Get a filled graph for an item."""
    session = requests.Session()

    try:
        # 🔹 Step 1: Log in to Zabbix Web UI
        login_data = {
            "name": ZABBIX_USER,
            "password": ZABBIX_PASSWORD,
            "enter": "Sign in"
        }

        login_response = session.post(f"{ZABBIX_URL}index.php", data=login_data)

        if login_response.status_code != 200:
            print("❌ Login failed:", login_response.text)
            return None

        # 🔹 Step 2: Fetch a filled graph with extended time period
        # Note: Using fill=1 parameter for filled graph
        graph_url = f"{ZABBIX_URL}chart.php?itemids[]={item_id}&width=800&height=400&period=86400&fill=1"
        
        log_debug(f"Requesting filled graph with URL: {graph_url}")
        
        response = session.get(graph_url, stream=True)
        return process_graph_response(response)
    except Exception as e:
        print(f"❌ Failed to fetch filled graph: {str(e)}. Falling back to default graph.")
        return get_default_graph(item_id)
    finally:
        session.close()

def process_graph_response(response):
    """Process the graph response and return the image content if successful."""
    # ✅ Check if the response is an actual PNG image
    content_type = response.headers.get("Content-Type", "")
    if response.status_code == 200 and "image/png" in content_type:
        print("✅ Graph fetched successfully!")
        return response.content
    else:
        print(f"❌ Failed to retrieve graph. HTTP Status: {response.status_code}")
        print(f"🔍 Response Content-Type: {content_type}")

        if "html" in content_type.lower():
            print("❌ Received an HTML page instead of an image. Zabbix login might have failed.")
            # Print the first 1000 characters of the response to help debug
            print("🔍 Response Content (First 1000 bytes):", response.content[:1000])
        else:
            print("🔍 Response Content (First 500 bytes):", response.content[:500])

        return None

def get_trigger_info(trigger_id):
    """Get trigger information from Zabbix API."""
    log_debug(f"Attempting to get trigger info for trigger_id: {trigger_id}")
    
    if not trigger_id:
        log_debug("No trigger_id provided")
        return None

    payload = {
        "jsonrpc": "2.0",
        "method": "trigger.get",
        "params": {
            "triggerids": trigger_id,
            "output": ["description", "priority", "status"],
            "selectHosts": ["host"]
        },
        "auth": ZABBIX_API_TOKEN,
        "id": 1
    }

    headers = {
        "Content-Type": "application/json"
    }

    try:
        log_debug("Making API request to get trigger information...")
        response = requests.post(
            ZABBIX_API,
            json=payload,
            headers=headers,
            verify=False,
            timeout=30
        )
        response.raise_for_status()
        result = response.json()

        if "result" in result and result["result"]:
            trigger_info = result["result"][0]
            log_debug(f"Trigger info retrieved successfully: {json.dumps(trigger_info)}")
            return {
                "description": trigger_info["description"],
                "priority": trigger_info["priority"],
                "host": trigger_info["hosts"][0]["host"] if trigger_info["hosts"] else "Unknown Host"
            }
        else:
            log_debug(f"❌ No trigger information found for trigger ID {trigger_id}")
            log_debug(f"API Response: {json.dumps(result)}")
            return None
            
    except Exception as e:
        log_debug(f"❌ Failed to get trigger information: {str(e)}")
        return None

def send_email(image_data, item_id, trigger_id=None):
    """Send an email with the graph image using SMTP settings fetched from Zabbix API."""
    log_debug(f"Preparing to send email for item_id: {item_id}, trigger_id: {trigger_id}")
    
    smtp_user, smtp_password, smtp_server, smtp_port = get_zabbix_macros()

    # Validate SMTP settings
    if not all([smtp_user, smtp_password, smtp_server, smtp_port]):
        missing_params = []
        if not smtp_user: missing_params.append("SMTP_USER")
        if not smtp_password: missing_params.append("SMTP_PASSWORD")
        if not smtp_server: missing_params.append("SMTP_SERVER")
        if not smtp_port: missing_params.append("SMTP_PORT")
        print(f"❌ Missing SMTP credentials: {', '.join(missing_params)}. Check Zabbix Macros.")
        return False

    # Validate image data
    if not image_data:
        print("❌ No image data provided for email attachment.")
        return False

    # Get trigger information if trigger_id is provided
    trigger_info = get_trigger_info(trigger_id) if trigger_id else None
    log_debug(f"Trigger info retrieved: {json.dumps(trigger_info) if trigger_info else 'None'}")

    # If recipient_email is not provided, default to environment variable
    recipient_email = RECIPIENT_EMAIL
    if not recipient_email:
        print("❌ No recipient email address specified in environment variables.")
        return False

    print(f"📧 Preparing to send email to {recipient_email}")
    print(f"📌 Using SMTP server: {smtp_server}:{smtp_port}")

    msg = MIMEMultipart()
    
    # Create subject with trigger information if available
    subject = "Zabbix Alert"
    if trigger_info:
        subject = f"Zabbix Alert - {trigger_info['host']}: {trigger_info['description']}"
    else:
        subject = f"Zabbix Alert - Graph Report (Item ID: {item_id})"
    
    msg["Subject"] = subject
    msg["From"] = smtp_user
    msg["To"] = recipient_email

    # Create HTML content with trigger information if available
    html_content = f"""
    <html>
        <body>
            <p>Selamlar,</p>
    """

    if trigger_info:
        html_content += f"""
            <p>Aşağıdaki alarm tetiklendi:</p>
            <ul>
                <li><strong>Host:</strong> {trigger_info['host']}</li>
                <li><strong>Alarm:</strong> {trigger_info['description']}</li>
                <li><strong>Öncelik:</strong> {trigger_info['priority']}</li>
            </ul>
            <p>İlgili grafiği aşağıda bulabilirsiniz:</p>
        """
    else:
        html_content += f"""
            <p>En güncel <strong>{item_id}</strong> ID'li grafik aşağıdaki gibidir:</p>
        """

    html_content += """
            <img src="cid:graph_image">
            <p>Saygılarımla.</p>
        </body>
    </html>
    """
    msg.attach(MIMEText(html_content, "html"))

    try:
        # Attach the graph image inline
        image_part = MIMEImage(image_data, _subtype="png")
        image_part.add_header("Content-ID", "<graph_image>")
        image_part.add_header("Content-Disposition", "inline", filename="graph.png")
        msg.attach(image_part)
        print("✅ Email message prepared successfully with image attachment")
    except Exception as e:
        print(f"❌ Failed to attach image to email: {str(e)}")
        return False

    try:
        print("🔄 Connecting to SMTP server...")
        server = smtplib.SMTP(smtp_server, int(smtp_port))
        server.set_debuglevel(0)  # Set to 0 to disable debug output
        
        print("🔒 Starting TLS encryption...")
        server.starttls()
        
        print("🔑 Attempting SMTP login...")
        server.login(smtp_user, smtp_password)
        
        print("📤 Sending email...")
        server.send_message(msg)
        
        print(f"✅ Email sent successfully to {recipient_email} with embedded graph!")
        server.quit()
        return True
        
    except smtplib.SMTPAuthenticationError as e:
        print(f"❌ SMTP Authentication failed: {str(e)}. Check your SMTP username and password.")
        return False
    except smtplib.SMTPConnectError as e:
        print(f"❌ Failed to connect to SMTP server: {str(e)}. Check if the server is accessible.")
        return False
    except smtplib.SMTPServerDisconnected as e:
        print(f"❌ Server disconnected unexpectedly: {str(e)}. Check your internet connection.")
        return False
    except smtplib.SMTPException as e:
        print(f"❌ SMTP error occurred: {str(e)}")
        return False
    except Exception as e:
        print(f"❌ Unexpected error while sending email: {str(e)}")
        return False
    finally:
        try:
            server.quit()
        except:
            pass

# Main script execution
if __name__ == "__main__":
    try:
        log_debug("Script started at: " + str(datetime.now()))
        log_debug(f"Arguments received: {sys.argv}")
        
        if len(sys.argv) < 2:
            log_debug("Usage: script.py <ITEM_ID> [TRIGGER_ID]")
            log_debug("Note: When called from Zabbix, use {ITEM.ID} and {TRIGGER.ID} as parameters")
            sys.exit(1)

        item_id = sys.argv[1]
        trigger_id = sys.argv[2] if len(sys.argv) > 2 else None
        
        log_debug(f"Processing with item_id: {item_id}, trigger_id: {trigger_id}")
        
        # Validate item_id before proceeding
        if not validate_item_id(item_id):
            log_debug(f"❌ Invalid item ID: {item_id}. Must be a positive integer.")
            sys.exit(1)

        # Log environment variables (excluding sensitive data)
        log_debug("Environment check:")
        log_debug(f"ZABBIX_URL: {ZABBIX_URL}")
        log_debug(f"RECIPIENT_EMAIL: {RECIPIENT_EMAIL}")
        log_debug(f"API Token present: {'Yes' if ZABBIX_API_TOKEN else 'No'}")
        log_debug(f"Zabbix user present: {'Yes' if ZABBIX_USER else 'No'}")

        # Get appropriate graph based on item type
        graph_image = get_graph_for_item(item_id, trigger_id)
        if graph_image:
            log_debug("Graph image retrieved successfully")
            if not send_email(graph_image, item_id, trigger_id):
                log_debug("❌ Email sending process failed. Check the error messages above.")
                sys.exit(1)
            log_debug("Email sending process completed successfully")
        else:
            log_debug("❌ Failed to retrieve the graph.")
            sys.exit(1)

    except Exception as e:
        log_debug(f"❌ Unexpected error in main: {str(e)}")
        import traceback
        log_debug(traceback.format_exc())
        sys.exit(1)
