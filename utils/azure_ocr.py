import os
import logging
import json
import re
import numpy as np
import cv2
from PIL import Image
import io

# We switch to EasyOCR as the "Core OCR Model" 
# It runs 100% locally, NO LLM, NO Cloud.
# On first run, it will automatically download the detection models.
try:
    import easyocr
    READER = easyocr.Reader(['en']) 
except ImportError:
    READER = None

try:
    import fitz # pymupdf
except ImportError:
    fitz = None

logger = logging.getLogger(__name__)

def _pdf_to_images(file_content):
    """
    Renders PDF pages as high-res images for OCR.
    """
    if fitz is None:
        return []
    try:
        doc = fitz.open(stream=file_content, filetype="pdf")
        images = []
        # Support max first 3 pages
        for i in range(min(len(doc), 3)):
            page = doc.load_page(i)
            # Render at 2x zoom for better OCR resolution
            mat = fitz.Matrix(2, 2)
            pix = page.get_pixmap(matrix=mat)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            images.append(np.array(img))
        doc.close()
        return images
    except Exception as e:
        logger.error(f"PDF conversion error: {e}")
        return []

def _normalize_date(date_str):
    if not date_str: return None
    try:
        from dateutil import parser
        # Convert 09-Apr-2026 or 09/04/2026 to 2026-04-09
        dt = parser.parse(date_str)
        return dt.strftime('%Y-%m-%d')
    except:
        return None

def analyze_invoice(file_content):
    """
    Pure Python Extraction using EasyOCR.
    """
    if READER is None:
        logger.error("EasyOCR not installed. Run: uv add easyocr")
        return None

    try:
        # Detect if PDF
        if file_content.startswith(b'%PDF'):
            if fitz is None:
                logger.warning("pymupdf (fitz) not installed. Unable to process PDF receipts.")
                return None
            
            logger.info("PDF detected. Converting pages to images for OCR...")
            images = _pdf_to_images(file_content)
            if not images:
                return None
            
            results = []
            for img in images:
                page_results = READER.readtext(img)
                results.extend(page_results)
        else:
            results = READER.readtext(file_content)

        raw_text = " ".join([res[1] for res in results])
        
        with open("ocr_debug_raw.txt", "w", encoding="utf-8") as f:
            f.write(raw_text)
        
        # 1. Amount Extraction (Prioritize 'Grand Total')
        amount = 0.0
        # Try Grand Total specifically
        grand_match = re.search(r"Grand\s*Total[^\d\n]*([\d,]+\.?\d*)", raw_text, re.IGNORECASE)
        if grand_match:
            amount = float(grand_match.group(1).replace(',', '').replace('74', '4')) # Fix potential ₹/7 confusion
        else:
            # Fallback to any Total
            total_match = re.search(r"Total[^\d\n]*([\d,]+\.?\d*)", raw_text, re.IGNORECASE)
            if total_match:
                amount = float(total_match.group(1).replace(',', ''))

        # If still 0, find the largest numerical value in the text
        if amount == 0:
            nums = re.findall(r"([\d,]+\.\d{2})", raw_text)
            if nums: amount = max([float(x.replace(',', '')) for x in nums])

        # 2. Date Extraction & Normalization
        # Support formats like DD/MM/YYYY, YYYY-MM-DD with optional spaces around separators
        date_patterns = [
            r"(\d{1,2}\s*[-/]\s*(?:\d{1,2}|[A-Za-z]{3})\s*[-/]\s*\d{2,4})", # 12 / 04 / 2016
            r"(\d{4}\s*[-/]\s*\d{1,2}\s*[-/]\s*\d{1,2})",                  # 2016 - 04 - 12
            r"Date\s*[:\-]?\s*(\d{1,2}\s*[-/]\s*\d{1,2}\s*[-/]\s*\d{2,4})",  # Date: 12/04/2016
            r"(\d{1,2}\s+[A-Za-z]{3}\s+\d{2,4})"                             # 12 Apr 2016
        ]
        
        final_date = None
        for pattern in date_patterns:
            match = re.search(pattern, raw_text, re.IGNORECASE)
            if match:
                # Clean up spaces for normalization
                clean_date = re.sub(r'\s+', '', match.group(1))
                final_date = _normalize_date(clean_date)
                if final_date: break

        # 3. Vendor Extraction
        vendor = "Unknown"
        raw_lower = raw_text.lower()
        
        # Priority 0: Known specific common vendors
        if "hathway" in raw_lower:
            vendor = "Hathway Cable & Datacom"
        elif "airtel" in raw_lower:
            vendor = "Airtel"
        elif "jio" in raw_lower:
            vendor = "Reliance Jio"
        # Priority 1: Specific labeled headers
        else:
            vendor_match = re.search(r"(?:Vendor|Merchant|Vendor Name|Billed By)\s*[:\-]?\s*([^,\n]+)", raw_text, re.IGNORECASE)
            if vendor_match:
                vendor = vendor_match.group(1).strip()
            else:
                # Priority 2: Look for prominent text at the TOP of the receipt
                potential_vendors = []
                for res in results[:10]: # Scan more top lines
                    txt = res[1].strip()
                    # Skip lines that look like: Dates, Invoices, Amounts, or generic headers
                    if (len(txt) > 3 and 
                        not re.search(r"\d{2,}", txt) and 
                        not any(kw in txt.lower() for kw in ["invoice", "tax", "bill", "pvt", "ltd", "receipt", "memo", "copy", "table", "total", "internet"])):
                        potential_vendors.append(txt)
                
                if potential_vendors:
                    vendor = potential_vendors[0]
                elif results:
                    vendor = results[0][1].strip()

        # 4. Category (Order by specificity to match EXACT database values)
        # Database categories: ['Phone', 'WiFi', 'Award', 'Certificate', 'Travel', 'Other', 'Tea/Coffee', 'Water', 'Snacks', 'Pantry', 'Miscellaneous']
        category = "Other"
        if any(x in raw_lower for x in ["internet", "hathway", "broadband", "wifi", "telecom", "recharge", "act"]): 
            category = "WiFi"
        elif any(x in raw_lower for x in ["phone", "mobile", "recharge", "airtel", "jio", "vodafone"]):
            category = "Phone"
        elif any(x in raw_lower for x in ["food", "lunch", "meal", "restaurant", "dining", "swiggy", "zomato", "snacks"]): 
            category = "Snacks"
        elif any(x in raw_lower for x in ["travel", "cab", "uber", "flight", "airways", "indigo", "air india", "ola"]): 
            category = "Travel"
        elif any(x in raw_lower for x in ["hotel", "stay", "accommodation", "room"]): 
            category = "Travel" # Default to travel for lodging if specific not there

        return {
            "amount": round(amount, 2),
            "vendor": vendor,
            "date": final_date,
            "category": category
        }
    except Exception as e:
        logger.error(f"OCR analyze_invoice error: {e}")
        return None
