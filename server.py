from fastapi import FastAPI, APIRouter, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field, ConfigDict
from typing import List, Optional
from datetime import datetime, timezone
import os
import CloudFlare
from dotenv import load_dotenv
from pathlib import Path
import logging
import uuid

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# MongoDB connection
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

# Cloudflare client - using API Key for full access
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
        
        # Store in MongoDB
        domain_doc = {
            'id': str(uuid.uuid4()),
            'domain': domain_data.domain,
            'whatsapp': domain_data.whatsapp,
            'provider': domain_data.provider,
            'ip_address': domain_data.ip_address,
            'cloudflare_zone_id': zone_id,
            'date_added': datetime.now(timezone.utc).isoformat(),
            'status': zone['status']
        }
        
        await db.domains.insert_one(domain_doc)
        
        return Domain(**domain_doc)
        
    except Exception as e:
        logger.error(f"Error creating domain: {str(e)}")
        raise HTTPException(status_code=400, detail=f"Gagal membuat domain: {str(e)}")

@api_router.get("/domains", response_model=List[Domain])
async def list_domains():
    domains = await db.domains.find({}, {"_id": 0}).to_list(1000)
    return domains

@api_router.get("/domains/{domain_id}", response_model=Domain)
async def get_domain(domain_id: str):
    domain = await db.domains.find_one({"id": domain_id}, {"_id": 0})
    if not domain:
        raise HTTPException(status_code=404, detail="Domain tidak ditemukan")
    return Domain(**domain)

@api_router.put("/domains/{domain_id}", response_model=Domain)
async def update_domain(domain_id: str, update_data: DomainUpdate):
    try:
        domain = await db.domains.find_one({"id": domain_id}, {"_id": 0})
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
            
            domain['ip_address'] = update_data.ip_address
        
        # Update WhatsApp if provided
        if update_data.whatsapp:
            domain['whatsapp'] = update_data.whatsapp
        
        # Update Provider if provided
        if update_data.provider:
            domain['provider'] = update_data.provider
        
        # Update in MongoDB
        await db.domains.update_one(
            {"id": domain_id},
            {"$set": domain}
        )
        
        return Domain(**domain)
        
    except Exception as e:
        logger.error(f"Error updating domain: {str(e)}")
        raise HTTPException(status_code=400, detail=f"Gagal update domain: {str(e)}")

@api_router.delete("/domains/{domain_id}")
async def delete_domain(domain_id: str):
    try:
        domain = await db.domains.find_one({"id": domain_id}, {"_id": 0})
        if not domain:
            raise HTTPException(status_code=404, detail="Domain tidak ditemukan")
        
        # Delete from Cloudflare
        zone_id = domain['cloudflare_zone_id']
        cf.zones.delete(zone_id)
        
        # Delete from MongoDB
        await db.domains.delete_one({"id": domain_id})
        
        return {"message": "Domain berhasil dihapus"}
        
    except Exception as e:
        logger.error(f"Error deleting domain: {str(e)}")
        raise HTTPException(status_code=400, detail=f"Gagal hapus domain: {str(e)}")

@api_router.get("/domains/export/csv")
async def export_domains_csv():
    from fastapi.responses import StreamingResponse
    import io
    import csv
    
    domains = await db.domains.find({}, {"_id": 0}).to_list(1000)
    
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=['domain', 'provider', 'whatsapp', 'ip_address', 'date_added', 'status'])
    writer.writeheader()
    
    for domain in domains:
        writer.writerow({
            'domain': domain['domain'],
            'provider': domain.get('provider', ''),
            'whatsapp': domain['whatsapp'],
            'ip_address': domain['ip_address'],
            'date_added': domain['date_added'],
            'status': domain['status']
        })
    
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=domains.csv"}
    )

app.include_router(api_router)

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()