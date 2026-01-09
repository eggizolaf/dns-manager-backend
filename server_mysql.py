from fastapi import FastAPI, APIRouter, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, ConfigDict
from typing import List, Optional
from datetime import datetime, timezone
import os
import CloudFlare
from dotenv import load_dotenv
from pathlib import Path
import logging
import uuid
import mysql.connector
from mysql.connector import pooling
import io
import csv

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# Database connection pool
db_config = {
    'host': os.environ.get('DB_HOST', 'localhost'),
    'user': os.environ.get('DB_USER'),
    'password': os.environ.get('DB_PASSWORD'),
    'database': os.environ.get('DB_NAME'),
    'pool_name': 'dns_pool',
    'pool_size': 5,
    'pool_reset_session': True
}

try:
    connection_pool = mysql.connector.pooling.MySQLConnectionPool(**db_config)
    logging.info("Database connection pool created successfully")
except Exception as e:
    logging.error(f"Failed to create database pool: {e}")
    raise

# Cloudflare client
CLOUDFLARE_API_KEY = os.environ.get('CLOUDFLARE_API_KEY')
CLOUDFLARE_EMAIL = os.environ.get('CLOUDFLARE_EMAIL')
CLOUDFLARE_ACCOUNT_ID = os.environ.get('CLOUDFLARE_ACCOUNT_ID')
cf = CloudFlare.CloudFlare(email=CLOUDFLARE_EMAIL, key=CLOUDFLARE_API_KEY)

app = FastAPI()
api_router = APIRouter(prefix="/api")

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Models
class LoginRequest(BaseModel):
    username: str
    password: str

class LoginResponse(BaseModel):
    success: bool
    message: str
    token: Optional[str] = None

class DomainCreate(BaseModel):
    domain: str
    whatsapp: str
    provider: str
    ip_address: str = "84.247.147.82"

class DomainUpdate(BaseModel):
    whatsapp: Optional[str] = None
    provider: Optional[str] = None
    ip_address: Optional[str] = None

class Domain(BaseModel):
    model_config = ConfigDict(extra="ignore")
    
    id: str
    domain: str
    whatsapp: str
    provider: str
    ip_address: str
    cloudflare_zone_id: str
    date_added: str
    status: str

def get_db_connection():
    """Get database connection from pool"""
    return connection_pool.get_connection()

# Authentication
@api_router.post("/auth/login", response_model=LoginResponse)
async def login(credentials: LoginRequest):
    if credentials.username == "eggizf" and credentials.password == "Bawang001.":
        return LoginResponse(
            success=True,
            message="Login berhasil",
            token="authenticated"
        )
    return LoginResponse(
        success=False,
        message="Username atau password salah"
    )

# Domain Management
@api_router.post("/domains", response_model=Domain)
async def create_domain(domain_data: DomainCreate):
    conn = None
    cursor = None
    try:
        # Create zone in Cloudflare
        zone = cf.zones.post(data={
            'account': {'id': CLOUDFLARE_ACCOUNT_ID},
            'name': domain_data.domain,
            'jump_start': False
        })
        
        zone_id = zone['id']
        
        # Create A record for root domain
        cf.zones.dns_records.post(zone_id, data={
            'type': 'A',
            'name': '@',
            'content': domain_data.ip_address,
            'ttl': 3600,
            'proxied': False
        })
        
        # Create CNAME for www
        cf.zones.dns_records.post(zone_id, data={
            'type': 'CNAME',
            'name': 'www',
            'content': domain_data.domain,
            'ttl': 3600,
            'proxied': False
        })
        
        # Create MX records
        mx_records = [
            {'host': 'mx1.mxfilter.net', 'priority': 10},
            {'host': 'mx2.mxfilter.net', 'priority': 10},
            {'host': 'mx3.mxfilter.net', 'priority': 20},
            {'host': 'mx4.mxfilter.net', 'priority': 20}
        ]
        
        for mx in mx_records:
            cf.zones.dns_records.post(zone_id, data={
                'type': 'MX',
                'name': '@',
                'content': mx['host'],
                'priority': mx['priority'],
                'ttl': 3600
            })
        
        # Create CNAME for mail
        cf.zones.dns_records.post(zone_id, data={
            'type': 'CNAME',
            'name': 'mail',
            'content': 'us1.workspace.org',
            'ttl': 3600,
            'proxied': False
        })
        
        # Create TXT SPF record
        cf.zones.dns_records.post(zone_id, data={
            'type': 'TXT',
            'name': '@',
            'content': 'v=spf1 include:_spf.workspace.org -all',
            'ttl': 3600
        })
        
        # Store in MySQL
        domain_id = str(uuid.uuid4())
        date_added = datetime.now(timezone.utc)
        
        conn = get_db_connection()
        cursor = conn.cursor()
        
        cursor.execute(
            """
            INSERT INTO domains (id, domain, whatsapp, provider, ip_address, cloudflare_zone_id, date_added, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (domain_id, domain_data.domain, domain_data.whatsapp, domain_data.provider,
             domain_data.ip_address, zone_id, date_added, zone['status'])
        )
        
        conn.commit()
        
        return Domain(
            id=domain_id,
            domain=domain_data.domain,
            whatsapp=domain_data.whatsapp,
            provider=domain_data.provider,
            ip_address=domain_data.ip_address,
            cloudflare_zone_id=zone_id,
            date_added=date_added.isoformat(),
            status=zone['status']
        )
        
    except Exception as e:
        logger.error(f"Error creating domain: {str(e)}")
        raise HTTPException(status_code=400, detail=f"Gagal membuat domain: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()

@api_router.get("/domains", response_model=List[Domain])
async def list_domains():
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        cursor.execute("SELECT * FROM domains ORDER BY date_added DESC")
        domains = cursor.fetchall()
        
        # Convert datetime to ISO string
        for domain in domains:
            if isinstance(domain['date_added'], datetime):
                domain['date_added'] = domain['date_added'].isoformat()
        
        return domains
        
    except Exception as e:
        logger.error(f"Error listing domains: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()

@api_router.get("/domains/{domain_id}", response_model=Domain)
async def get_domain(domain_id: str):
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        cursor.execute("SELECT * FROM domains WHERE id = %s", (domain_id,))
        domain = cursor.fetchone()
        
        if not domain:
            raise HTTPException(status_code=404, detail="Domain tidak ditemukan")
        
        if isinstance(domain['date_added'], datetime):
            domain['date_added'] = domain['date_added'].isoformat()
        
        return Domain(**domain)
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting domain: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()

@api_router.put("/domains/{domain_id}", response_model=Domain)
async def update_domain(domain_id: str, update_data: DomainUpdate):
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        # Get existing domain
        cursor.execute("SELECT * FROM domains WHERE id = %s", (domain_id,))
        domain = cursor.fetchone()
        
        if not domain:
            raise HTTPException(status_code=404, detail="Domain tidak ditemukan")
        
        zone_id = domain['cloudflare_zone_id']
        
        # Update IP if provided
        if update_data.ip_address:
            # Get existing A record
            records = cf.zones.dns_records.get(zone_id, params={'type': 'A', 'name': domain['domain']})
            if records:
                record_id = records[0]['id']
                cf.zones.dns_records.put(zone_id, record_id, data={
                    'type': 'A',
                    'name': '@',
                    'content': update_data.ip_address,
                    'ttl': 3600,
                    'proxied': False
                })
            
            cursor.execute(
                "UPDATE domains SET ip_address = %s WHERE id = %s",
                (update_data.ip_address, domain_id)
            )
        
        # Update WhatsApp if provided
        if update_data.whatsapp:
            cursor.execute(
                "UPDATE domains SET whatsapp = %s WHERE id = %s",
                (update_data.whatsapp, domain_id)
            )
        
        # Update provider if provided
        if update_data.provider:
            cursor.execute(
                "UPDATE domains SET provider = %s WHERE id = %s",
                (update_data.provider, domain_id)
            )
        
        conn.commit()
        
        # Fetch updated domain
        cursor.execute("SELECT * FROM domains WHERE id = %s", (domain_id,))
        updated_domain = cursor.fetchone()
        
        if isinstance(updated_domain['date_added'], datetime):
            updated_domain['date_added'] = updated_domain['date_added'].isoformat()
        
        return Domain(**updated_domain)
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating domain: {str(e)}")
        raise HTTPException(status_code=400, detail=f"Gagal update domain: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()

@api_router.delete("/domains/{domain_id}")
async def delete_domain(domain_id: str):
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        # Get domain
        cursor.execute("SELECT * FROM domains WHERE id = %s", (domain_id,))
        domain = cursor.fetchone()
        
        if not domain:
            raise HTTPException(status_code=404, detail="Domain tidak ditemukan")
        
        # Delete from Cloudflare
        zone_id = domain['cloudflare_zone_id']
        cf.zones.delete(zone_id)
        
        # Delete from MySQL
        cursor.execute("DELETE FROM domains WHERE id = %s", (domain_id,))
        conn.commit()
        
        return {"message": "Domain berhasil dihapus"}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting domain: {str(e)}")
        raise HTTPException(status_code=400, detail=f"Gagal hapus domain: {str(e)}")
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()

@api_router.get("/domains/export/csv")
async def export_domains_csv():
    conn = None
    cursor = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        
        cursor.execute("SELECT * FROM domains ORDER BY date_added DESC")
        domains = cursor.fetchall()
        
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=['domain', 'whatsapp', 'provider', 'ip_address', 'date_added', 'status'])
        writer.writeheader()
        
        for domain in domains:
            writer.writerow({
                'domain': domain['domain'],
                'whatsapp': domain['whatsapp'],
                'provider': domain['provider'],
                'ip_address': domain['ip_address'],
                'date_added': domain['date_added'].isoformat() if isinstance(domain['date_added'], datetime) else domain['date_added'],
                'status': domain['status']
            })
        
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=domains.csv"}
        )
        
    except Exception as e:
        logger.error(f"Error exporting CSV: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if cursor:
            cursor.close()
        if conn:
            conn.close()

app.include_router(api_router)

@app.on_event("shutdown")
async def shutdown():
    """Cleanup on shutdown"""
    logger.info("Application shutting down...")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
