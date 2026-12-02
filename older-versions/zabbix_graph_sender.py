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
import configparser

# Load environment variables
load_dotenv()

# Zabbix API details
ZABBIX_URL = os.getenv("ZABBIX_URL", "http://your-zabbix-server/zabbix/")
ZABBIX_API = f"{ZABBIX_URL}api_jsonrpc.php"

# Use environment variables for sensitive data
ZABBIX_API_TOKEN = os.getenv("ZABBIX_API_TOKEN")
ZABBIX_USER = os.getenv("ZABBIX_USER")
ZABBIX_PASSWORD = os.getenv("ZABBIX_PASSWORD")

# Customer INI file path
CUSTOMERS_INI_PATH = os.getenv("CUSTOMERS_INI_PATH", "/etc/zabbix/customers.ini")

# Set up logging
log_file = "/tmp/zabbix_graph_sender.log"
logging.basicConfig(
    filename=log_file,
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
        log_debug("❌ SSL verification failed. Check your SSL certificates and ensure the Zabbix URL is correct.")
        return None
    except requests.exceptions.Timeout:
        log_debug("❌ Request timed out. Check your network connection and Zabbix server status.")
        return None
    except requests.exceptions.RequestException as e:
        log_debug(f"❌ Request failed: {str(e)}. Please check the API endpoint and your network connection.")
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
            log_debug(f"❌ API Error: {result}")
            return None
    except json.JSONDecodeError:
        log_debug("❌ Failed to parse macro response from Zabbix API. Ensure the API response is in JSON format.")
        return None

def is_disk_space_alert(item_name):
    item_name = item_name.lower()
    return (
        "space utilization" in item_name
        or "disk space" in item_name
        or "vfs.fs.pused" in item_name
        or "used" in item_name
    )

def get_item_info(item_id):
    """Get information about the item to determine the appropriate graph type."""
    if not validate_item_id(item_id):
        log_debug(f"❌ Invalid item ID: {item_id}. Must be a positive integer.")
        return None
    
    payload = {
        "jsonrpc": "2.0",
        "method": "item.get",
        "params": {
            "output": ["itemid", "name", "key_", "hostid", "value_type", "units", "lastvalue"],
            "itemids": item_id,
            "selectHosts": ["host", "name"]
        },
        "id": 1
    }
    
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {ZABBIX_API_TOKEN}"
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

def find_disk_space_items(host_id, original_item_id):
    """Find percentage and absolute disk space items for the given host and filesystem."""
    log_debug(f"Looking for disk space items for host ID {host_id}")
    
    # Get information about the original item to extract filesystem path
    original_item = get_item_info(original_item_id)
    if not original_item:
        log_debug(f"❌ Could not retrieve information for original item ID {original_item_id}")
        return None, None
    
    original_key = original_item.get("key_", "")
    original_name = original_item.get("name", "")
    
    # Extract filesystem path if present
    fs_path = None
    fs_path_match = re.search(r'vfs\.fs\.[^,]*\[([^,]+)', original_key)
    if fs_path_match:
        fs_path = fs_path_match.group(1)
        log_debug(f"Original item has filesystem path: {fs_path}")
    
    # If no filesystem path in key, try to extract from name
    if not fs_path:
        # Look for patterns like "on /path" or "on C:" in the name
        name_path_match = re.search(r'on\s+([/\\][^,\s]+|[A-Z]:\\|[A-Z]:)', original_name)
        if name_path_match:
            fs_path = name_path_match.group(1)
            log_debug(f"Extracted filesystem path from name: {fs_path}")

    # Get all disk space items for this host
    payload = {
        "jsonrpc": "2.0",
        "method": "item.get",
        "params": {
            "output": ["itemid", "name", "key_", "units", "lastvalue"],
            "hostids": host_id,
            "search": {
                "key_": "vfs.fs"
            },
            "searchWildcardsEnabled": True,
            "sortfield": "name"
        },
        "id": 1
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
            verify=False,
            timeout=30
        )
        
        result = response.json()
        
        if "result" in result and result["result"]:
            log_debug(f"Found {len(result['result'])} disk space items")
            
            # Initialize variables to store the best matches
            percent_item = None
            absolute_item = None
            
            # First, try to find items with the same filesystem path
            if fs_path:
                for item in result["result"]:
                    item_key = item.get("key_", "")
                    item_name = item.get("name", "")
                    item_units = item.get("units", "")
                    
                    # Check if this item is for the same filesystem
                    if fs_path in item_key or fs_path in item_name:
                        # Check if it's a percentage item
                        if "%" in item_units and not percent_item:
                            log_debug(f"Found percentage item for {fs_path}: {item['name']} (ID: {item['itemid']})")
                            percent_item = item
                        
                        # Check if it's an absolute item (B, KB, MB, GB, TB)
                        if re.search(r'[KMGT]?B$', item_units) and not absolute_item:
                            log_debug(f"Found absolute item for {fs_path}: {item['name']} (ID: {item['itemid']})")
                            absolute_item = item
                        
                        # If we found both types, we can stop searching
                        if percent_item and absolute_item:
                            break
                        
            # If we didn't find both types with filesystem path, look for any matching items
            if not percent_item:
                for item in result["result"]:
                    if "%" in item.get("units", "") and ("free" in item.get("name", "").lower() or "used" in item.get("name", "").lower()):
                        log_debug(f"Found percentage item: {item['name']} (ID: {item['itemid']})")
                        percent_item = item
                        break
            
            if not absolute_item:
                for item in result["result"]:
                    units = item.get("units", "")
                    if re.search(r'[KMGT]?B$', units) and ("free" in item.get("name", "").lower() or "used" in item.get("name", "").lower()):
                        log_debug(f"Found absolute item: {item['name']} (ID: {item['itemid']})")
                        absolute_item = item
                        break
            
            return percent_item, absolute_item
        else:
            log_debug(f"No disk space items found for host ID {host_id}")
            return None, None
    except Exception as e:
        log_debug(f"❌ Error finding disk space items: {str(e)}")
        return None, None

def format_disk_space_info(percent_item, absolute_item, original_item):
    """Format disk space information with both percentage and absolute values."""
    if not percent_item and not absolute_item:
        return None
    
    # Extract filesystem path or disk name
    fs_path = None
    original_name = original_item.get("name", "")
    original_key = original_item.get("key_", "")
    
    # Try to extract from key
    fs_path_match = re.search(r'vfs\.fs\.[^,]*\[([^,]+)', original_key)
    if fs_path_match:
        fs_path = fs_path_match.group(1)
    
    # If no filesystem path in key, try to extract from name
    if not fs_path:
        # Look for patterns like "on /path" or "on C:" in the name
        name_path_match = re.search(r'on\s+([/\\][^,\s]+|[A-Z]:\\|[A-Z]:)', original_name)
        if name_path_match:
            fs_path = name_path_match.group(1)
    
    # If still no filesystem path, use a generic name
    if not fs_path:
        fs_path = "disk"
    
    # Format the information
    info = ""
    
    # Add percentage information if available
    if percent_item:
        percent_value = percent_item.get("lastvalue", "N/A")
        try:
            percent_value = float(percent_value)
            info += f"{percent_value:.1f}%"
        except (ValueError, TypeError):
            info += f"{percent_value}%"
    
    # Add absolute information if available
    if absolute_item:
        absolute_value = absolute_item.get("lastvalue", "N/A")
        units = absolute_item.get("units", "")
        
        # If the value is in bytes, convert to a more readable format
        try:
            absolute_value = float(absolute_value)
            
            # Convert to GB if the value is large enough
            if units == "B":
                if absolute_value >= 1e9:  # More than 1 GB
                    absolute_value /= 1e9
                    units = "GB"
                elif absolute_value >= 1e6:  # More than 1 MB
                    absolute_value /= 1e6
                    units = "MB"
                elif absolute_value >= 1e3:  # More than 1 KB
                    absolute_value /= 1e3
                    units = "KB"
            
            # Format the absolute value
            if info:  # If we already have percentage info
                info += f" ({absolute_value:.2f} {units})"
            else:
                info += f"{absolute_value:.2f} {units}"
        except (ValueError, TypeError):
            if info:  # If we already have percentage info
                info += f" ({absolute_value} {units})"
            else:
                info += f"{absolute_value} {units}"
    
    # Add filesystem path
    if info:
        info += f" on {fs_path}"
    
    return info

def get_graph_for_item(item_id, trigger_id=None):
    """Fetch graph from Zabbix Web UI using the appropriate graph type based on the item."""
    # Validate item_id before proceeding
    if not validate_item_id(item_id):
        log_debug("❌ Invalid item ID. Must be a positive integer.")
        return None, None
    
    # Get item information to determine the appropriate graph type
    item_info = get_item_info(item_id)
    if not item_info:
        log_debug(f"❌ Could not retrieve item information for item ID {item_id}")
        # Fall back to default graph if item info can't be retrieved
        return get_default_graph(item_id), None
    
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
    
    disk_space_info = None
    if is_disk_space:
        # For disk space items, get both percentage and absolute values
        percent_item, absolute_item = find_disk_space_items(host_id, item_id)
        
        # Format disk space information
        disk_space_info = format_disk_space_info(percent_item, absolute_item, item_info)
        log_debug(f"Disk space info: {disk_space_info}")
        
        # For the graph, prioritize percentage items
        if percent_item:
            log_debug(f"Using percentage disk space item (ID: {percent_item['itemid']}) for graph.")
            return get_default_graph(percent_item["itemid"]), disk_space_info
        else:
            log_debug(f"No percentage disk space item found, using original item.")
            return get_default_graph(item_id), disk_space_info
    elif "memory" in item_key or "memory" in item_name or "mem" in item_key:
        log_debug(f"Item appears to be memory-related. Using filled graph.")
        return get_filled_graph(item_id), None
    else:
        # For all other items including CPU, use default line graph
        log_debug(f"Using default graph type for item.")
        return get_default_graph(item_id), None

def get_default_graph(item_id):
    """Get the default line graph for an item."""
    session = requests.Session()

    try:
        # Step 1: Log in to Zabbix Web UI
        login_data = {
            "name": ZABBIX_USER,
            "password": ZABBIX_PASSWORD,
            "enter": "Sign in"
        }

        login_response = session.post(f"{ZABBIX_URL}index.php", data=login_data)

        if login_response.status_code != 200:
            log_debug(f"❌ Login failed: {login_response.text}")
            return None

        # Step 2: Fetch the default line graph
        graph_url = f"{ZABBIX_URL}chart.php?itemids[]={item_id}&width=800&height=400&period=3600"
        
        log_debug(f"Requesting default graph with URL: {graph_url}")
        
        response = session.get(graph_url, stream=True)
        return process_graph_response(response)
    except Exception as e:
        log_debug(f"❌ Failed to fetch graph: {str(e)}. Ensure the Zabbix server is accessible and the item ID is correct.")
        return None
    finally:
        session.close()

def get_filled_graph(item_id):
    """Get a filled graph for an item."""
    session = requests.Session()

    try:
        # Step 1: Log in to Zabbix Web UI
        login_data = {
            "name": ZABBIX_USER,
            "password": ZABBIX_PASSWORD,
            "enter": "Sign in"
        }

        login_response = session.post(f"{ZABBIX_URL}index.php", data=login_data)

        if login_response.status_code != 200:
            log_debug(f"❌ Login failed: {login_response.text}")
            return None

        # Step 2: Fetch a filled graph with extended time period
        # Note: Using fill=1 parameter for filled graph
        graph_url = f"{ZABBIX_URL}chart.php?itemids[]={item_id}&width=800&height=400&period=86400&fill=1"
        
        log_debug(f"Requesting filled graph with URL: {graph_url}")
        
        response = session.get(graph_url, stream=True)
        return process_graph_response(response)
    except Exception as e:
        log_debug(f"❌ Failed to fetch filled graph: {str(e)}. Falling back to default graph.")
        return get_default_graph(item_id)
    finally:
        session.close()

def get_customer_email_info(customer_id):
    """Get customer email information from INI file."""
    config = configparser.ConfigParser()

    try:
        if not os.path.exists(CUSTOMERS_INI_PATH):
            log_debug(f"❌ Customer INI file not found at: {CUSTOMERS_INI_PATH}")
            return None, None, None

        config.read(CUSTOMERS_INI_PATH)

        if customer_id not in config:
            log_debug(f"❌ Customer ID '{customer_id}' not found in config file: {CUSTOMERS_INI_PATH}.")
            return None, None, None

        to_email = config[customer_id].get("to", "").strip()
        cc_emails_raw = config[customer_id].get("cc", "").strip()
        bcc_emails_raw = config[customer_id].get("bcc", "").strip()

        # Parse CC emails
        cc_email_list = []
        if cc_emails_raw:
            cc_email_list = [email.strip() for email in cc_emails_raw.split(",") if email.strip()]

        # Parse BCC emails
        bcc_email_list = []
        if bcc_emails_raw:
            bcc_email_list = [email.strip() for email in bcc_emails_raw.split(",") if email.strip()]

        return to_email, cc_email_list, bcc_email_list

    except Exception as e:
        log_debug(f"❌ Error reading customer config file: {e}")
        return None, None, None

def process_graph_response(response):
    """Process the graph response and return the image content if successful."""
    # Check if the response is an actual PNG image
    content_type = response.headers.get("Content-Type", "")
    if response.status_code == 200 and "image/png" in content_type:
        log_debug("✅ Graph fetched successfully!")
        return response.content
    else:
        log_debug(f"❌ Failed to fetch graph. Status: {response.status_code}, Content-Type: {content_type}")
        log_debug(f"Response content: {response.text[:500]}...")  # Log first 500 chars of content
        return None

def get_trigger_info(trigger_id):
    """Fetch trigger information from Zabbix API."""
    payload = {
        "jsonrpc": "2.0",
        "method": "trigger.get",
        "params": {
            "output": ["triggerid", "description", "priority"],
            "triggerids": trigger_id,
            "selectHosts": ["host", "name"]
        },
        "id": 1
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
            verify=False,
            timeout=30
        )
        response.raise_for_status()
        result = response.json()
        
        if "result" in result and result["result"]:
            trigger_info = result["result"][0]
            # Extract host name from the selectHosts array
            if "hosts" in trigger_info and len(trigger_info["hosts"]) > 0:
                trigger_info["host"] = trigger_info["hosts"][0]["name"]
            else:
                trigger_info["host"] = "Unknown Host"
            log_debug(f"Trigger info retrieved: {json.dumps(trigger_info)}")
            return trigger_info
        else:
            log_debug(f"❌ No trigger found with ID {trigger_id}")
            return None
            
    except Exception as e:
        log_debug(f"❌ Failed to get trigger information: {str(e)}")
        return None

def send_email(image_data, item_id, trigger_id=None, disk_space_info=None, customer_id=None):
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
        log_debug(f"❌ Missing SMTP credentials: {', '.join(missing_params)}. Check Zabbix Macros.")
        return False

    to_email, cc_emails, bcc_emails = get_customer_email_info(customer_id)
    if not to_email:
        log_debug("❌ No recipient email found for this customer ID.")
        return False

    msg = MIMEMultipart()
    msg["From"] = smtp_user
    msg["To"] = to_email
    if cc_emails:
        msg["Cc"] = ", ".join(cc_emails)
    # BCC is handled at the SMTP level, not in the message header

    # Validate image data
    if not image_data:
        log_debug("❌ No image data provided for email attachment.")
        return False

    # Get trigger information if trigger_id is provided
    trigger_info = get_trigger_info(trigger_id) if trigger_id else None
    log_debug(f"Trigger info retrieved: {json.dumps(trigger_info) if trigger_info else 'None'}")

    log_debug(f"📧 Preparing to send email to {to_email}")
    log_debug(f"📌 Using SMTP server: {smtp_server}:{smtp_port}")
    
    # Create subject with trigger information if available
    subject = "Zabbix Alert"
    if trigger_info:
        subject = f"Zabbix Alert - {trigger_info['host']}: {trigger_info['description']}"
    else:
        subject = f"Zabbix Alert - Graph Report (Item ID: {item_id})"
    
    msg["Subject"] = subject

    # Create HTML content with trigger information if available
    html_content = """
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
        """
        
        # Add disk space information if available
        if disk_space_info:
            html_content += f"""
            <p><strong>Disk Durumu:</strong> {disk_space_info}</p>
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
        log_debug("✅ Email message prepared successfully with image attachment")
    except Exception as e:
        log_debug(f"❌ Failed to attach image to email: {str(e)}")
        return False

    try:
        log_debug("🔄 Connecting to SMTP server...")
        server = smtplib.SMTP(smtp_server, int(smtp_port))
        server.set_debuglevel(0)  # Set to 0 to disable debug output
        
        log_debug("🔒 Starting TLS encryption...")
        server.starttls()
        
        log_debug("🔑 Attempting SMTP login...")
        server.login(smtp_user, smtp_password)
        
        log_debug("📤 Sending email...")
        # Prepare recipient list including TO, CC, and BCC
        recipients = [to_email]
        if cc_emails:
            recipients.extend(cc_emails)
        if bcc_emails:
            recipients.extend(bcc_emails)
        
        server.sendmail(smtp_user, recipients, msg.as_string())
        
        log_debug(f"✅ Email sent successfully to {to_email} with embedded graph!")
        server.quit()
        return True
        
    except smtplib.SMTPAuthenticationError as e:
        log_debug(f"❌ SMTP Authentication failed: {str(e)}. Check your SMTP username and password.")
        return False
    except smtplib.SMTPConnectError as e:
        log_debug(f"❌ Failed to connect to SMTP server: {str(e)}. Check if the server is accessible.")
        return False
    except smtplib.SMTPServerDisconnected as e:
        log_debug(f"❌ Server disconnected unexpectedly: {str(e)}. Check your internet connection.")
        return False
    except smtplib.SMTPException as e:
        log_debug(f"❌ SMTP error occurred: {str(e)}")
        return False
    except Exception as e:
        log_debug(f"❌ Unexpected error while sending email: {str(e)}")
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

        # Expected arguments: item_id, trigger_id, customer_id
        if len(sys.argv) < 4:
            log_debug("Usage: python3 zabbix_graph_sender.py <item_id> <trigger_id> <customer_id>")
            sys.exit(1)

        item_id = sys.argv[1]
        trigger_id = sys.argv[2]
        customer_id = sys.argv[3]

        log_debug(f"Received item_id: {item_id}, trigger_id: {trigger_id}, customer_id: {customer_id}")

        graph_image_data, disk_info = get_graph_for_item(item_id, trigger_id)

        if graph_image_data:
            log_debug("Graph image data obtained. Sending email...")
            send_email(graph_image_data, item_id, trigger_id, disk_info, customer_id)
        else:
            log_debug("❌ Could not obtain graph image data. Email not sent.")

    except Exception as e:
        log_debug(f"❌ An unexpected error occurred in main: {str(e)}")
        sys.exit(1)

