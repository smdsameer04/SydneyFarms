export type ApiVariant = { id:string; weight:string; price:number|string; active:boolean };
export type ApiProduct = { id:string; name:string; slug:string; description:string; category:string; price:number|string; image:string; active:boolean; variants:ApiVariant[]; rating?:number; review_count?:number };
export type UiProduct = Omit<ApiProduct,'price'> & { price:number; desc:string; unit:string; rating:number };
export type ApiCartLine = { id:string; product_id:string; variant_id:string; product_name:string; slug:string; image:string; weight:string; quantity:number; price:number|string; subtotal:number|string };
export type ApiCart = { id:string; items:ApiCartLine[]; subtotal:number|string; delivery_charge:number|string|null; total:number|string|null };
export type ApiDeliveryQuote = { subtotal:number|string; delivery_charge:number|string; total:number|string; note:string|null };
export type ApiDeliveryCheck = { eligible:boolean; message:string };
export type ApiOrderItem = { id:string; product_id:string; variant_id:string; product_name:string; weight:string; quantity:number; price:number|string; subtotal:number|string };
export type ApiOrder = { id:string; user_id:string; order_number:string; subtotal:number|string; delivery_charge:number|string; total:number|string; payment_status:string; payment_provider:string|null; payment_order_id:string|null; payment_id:string|null; paid_at:string|null; reservation_expires_at:string|null; order_status:string; shipping_name:string; shipping_phone:string; shipping_email:string; address:string; city:string; state:string; postal_code:string; country:string; created_at:string; items:ApiOrderItem[] };
export type PaymentStart = {order:ApiOrder;key_id:string;razorpay_order_id:string;amount:number;currency:string};

const devApiBase = `http://${window.location.hostname}:8000/api`;
const API_BASE = (import.meta.env.VITE_API_BASE_URL || (import.meta.env.DEV ? devApiBase : '/api')).replace(/\/$/, '');
let csrfToken:string|undefined;
// Remove the pre-cookie JWT left by earlier storefront versions without reading it.
try{localStorage.removeItem('sf-access-token')}catch{}
const unsafe=(method?:string)=>Boolean(method&&['POST','PUT','PATCH','DELETE'].includes(method.toUpperCase()));
async function ensureCsrf(){
  if(csrfToken)return csrfToken;
  const response=await fetch(`${API_BASE}/auth/csrf`,{credentials:'include'});
  if(!response.ok)throw new Error('Could not initialize a secure session. Please retry.');
  csrfToken=(await response.json() as {csrf_token:string}).csrf_token;
  return csrfToken;
}

async function request<T>(path:string, init:RequestInit = {}, csrfRetried=false):Promise<T>{
  const headers = new Headers(init.headers);
  if(init.body && !headers.has('Content-Type')) headers.set('Content-Type','application/json');
  if(unsafe(init.method))headers.set('X-CSRF-Token',await ensureCsrf());
  const response=await fetch(`${API_BASE}${path}`,{...init,headers,credentials:'include'});
  if(!response.ok){
    if(response.status===401&&!['/auth/login','/auth/register','/auth/csrf'].includes(path)){csrfToken=undefined;if(path!=='/auth/me')window.dispatchEvent(new Event('sydneyfarms:unauthorized'))}
    let message=`Request failed (${response.status})`;
    try{const body=await response.json();message=body.detail||message}catch{}
    if(response.status===403&&unsafe(init.method)&&!csrfRetried&&message==='CSRF validation failed'){csrfToken=undefined;return request<T>(path,init,true)}
    throw new Error(typeof message==='string'?message:'The request could not be completed.');
  }
  if(path==='/auth/logout')csrfToken=undefined;
  if(response.status===204) return undefined as T;
  return response.json() as Promise<T>;
}
const json=(method:string,data?:unknown):RequestInit=>({method,...(data===undefined?{}:{body:JSON.stringify(data)})});

export function toUiProduct(p:ApiProduct):UiProduct{
  const variants=p.variants?.filter(v=>v.active) || [];
  const variant=(['anjeer-figs','fresh-anjeer','dried-anjeer'].includes(p.slug)&&variants.find(v=>v.weight.replace(/\s/g,'').toLowerCase()==='1kg')) || variants[0] || p.variants?.[0];
  return {...p,price:Number(variant?.price ?? p.price),desc:p.description,unit:variant?.weight ?? 'Standard',rating:Number(p.rating||0)};
}
export const api={
  products:(query='')=>request<{items:ApiProduct[];total:number;page:number;page_size:number}>(`/products${query?`?${query}`:''}`),
  product:(slug:string)=>request<ApiProduct>(`/products/slug/${encodeURIComponent(slug)}`),
  categories:()=>request<Array<{id:string;name:string;slug:string;description:string;image:string;active:boolean}>>('/categories'),
  register:(data:{name:string;email:string;password:string;phone?:string})=>request<{user:ApiUser}>('/auth/register',json('POST',data)),
  login:(data:{email:string;password:string})=>request<{user:ApiUser}>('/auth/login',json('POST',data)),
  requestPhoneOtp:(phone:string)=>request<{challenge_id:string;detail:string;cooldown_seconds:number}>('/auth/otp/request',json('POST',{phone})),
  verifyPhoneOtp:(challenge_id:string,code:string)=>request<{user:ApiUser}>('/auth/otp/verify',json('POST',{challenge_id,code})),
  logout:()=>request<{detail:string}>('/auth/logout',json('POST')),
  me:()=>request<ApiUser>('/auth/me'),
  cart:()=>request<ApiCart>('/cart'),
  addCart:(product_id:string,variant_id:string,quantity:number)=>request<ApiCart>('/cart/items',json('POST',{product_id,variant_id,quantity})),
  updateCart:(itemId:string,quantity:number)=>request<ApiCart>(`/cart/items/${itemId}`,json('PUT',{quantity})),
  removeCart:(itemId:string)=>request<ApiCart>(`/cart/items/${itemId}`,{method:'DELETE'}),
  clearCart:()=>request<ApiCart>('/cart',{method:'DELETE'}),
  deliveryQuote:(data:ShippingInput)=>request<ApiDeliveryQuote>('/delivery/quote',json('POST',data)),
  deliveryCheck:(slug:string,postal_code:string,city='',state='')=>request<ApiDeliveryCheck>('/delivery/check',json('POST',{slug,postal_code,city,state,country:'India'})),
  orders:()=>request<ApiOrder[]>('/orders'),
  createPaymentOrder:(data:ShippingInput)=>request<PaymentStart>('/payments/create-order',json('POST',data)),
  retryPayment:(orderId:string)=>request<PaymentStart>(`/payments/retry/${encodeURIComponent(orderId)}`,json('POST')),
  verifyPayment:(data:{order_id:string;razorpay_order_id:string;razorpay_payment_id:string;razorpay_signature:string})=>request<{verified:boolean;order:ApiOrder}>('/payments/verify',json('POST',data)),
  reviews:(productId:string)=>request<ApiReview[]>(`/products/${productId}/reviews`),
  addReview:(productId:string,data:{rating:number;review:string})=>request<ApiReview>(`/products/${productId}/reviews`,json('POST',data)),
  contact:(data:{name:string;email:string;phone?:string;subject:string;message:string})=>request<ApiContact>('/contact',json('POST',data)),
  adminDashboard:()=>request<Record<string,number|string>>('/admin/dashboard'),
  adminProducts:()=>request<ApiProduct[]>('/admin/products'),
  createProduct:(data:ProductWrite)=>request<ApiProduct>('/admin/products',json('POST',data)),
  updateProduct:(id:string,data:ProductWrite)=>request<ApiProduct>(`/admin/products/${id}`,json('PUT',data)),
  deleteProduct:(id:string)=>request<void>(`/admin/products/${id}`,{method:'DELETE'}),
  adminCategories:()=>request<Array<{id:string;name:string;slug:string;description:string;image:string;active:boolean}>>('/admin/categories'),
  createCategory:(data:CategoryWrite)=>request<CategoryRecord>('/admin/categories',json('POST',data)),
  updateCategory:(id:string,data:CategoryWrite)=>request<CategoryRecord>(`/admin/categories/${id}`,json('PUT',data)),
  deleteCategory:(id:string)=>request<void>(`/admin/categories/${id}`,{method:'DELETE'}),
  adminOrders:()=>request<ApiOrder[]>('/admin/orders'),
  adminCustomers:()=>request<ApiUser[]>('/admin/customers'),
  adminReviews:()=>request<ApiReview[]>('/admin/reviews'),
  adminContact:()=>request<ApiContact[]>('/admin/contact-messages'),
  updateContact:(id:string,status:string)=>request<ApiContact>(`/admin/contact-messages/${id}`,json('PUT',{status})),
  moderateReview:(id:string,status:string)=>request<ApiReview>(`/admin/reviews/${id}`,json('PUT',{status})),
  deleteReview:(id:string)=>request<void>(`/admin/reviews/${id}`,{method:'DELETE'}),
  updateOrder:(id:string,order_status:string)=>request<ApiOrder>(`/admin/orders/${id}/status`,json('PUT',{order_status})),
};
export type ApiUser={id:string;name:string;email:string;phone:string|null;role:string;created_at:string};
export type ApiReview={id:string;user_id:string;product_id:string;rating:number;review:string;status:string;created_at:string;updated_at:string};
export type ApiContact={id:string;name:string;email:string;phone:string|null;subject:string;message:string;status:string;created_at:string};
export type ShippingInput={shipping_name:string;shipping_phone:string;shipping_email:string;address:string;city:string;state:string;postal_code:string;country:string};
export type ProductWrite={name:string;slug:string;description:string;category:string;price:number;image:string;active:boolean;variants:Array<{weight:string;price:number;active:boolean}>};
export type CategoryRecord={id:string;name:string;slug:string;description:string;image:string;active:boolean};
export type CategoryWrite={name:string;slug:string;description:string;image:string;active:boolean};
